"""
whoop_export.py — Export your personal WHOOP data to JSON and CSV files.

Usage:
    python whoop_export.py

On first run, your browser will open to WHOOP's authorization page. After you
approve access, the script captures the redirect automatically — you'll see a
"Authorization successful!" page in your browser. Return to the terminal and
the export will continue on its own.

Subsequent runs reuse saved tokens and auto-refresh them when needed.
"""

import http.server
import json
import os
import secrets
import time
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pandas as pd
import requests
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
API_BASE  = "https://api.prod.whoop.com/developer/v2"

DATA_DIR   = Path("whoop_data")
TOKEN_FILE = DATA_DIR / "tokens.json"

# All scopes granted in your WHOOP developer app registration
SCOPES = "offline read:recovery read:cycles read:sleep read:workout read:profile read:body_measurement"

# Paginated endpoints: (API path, display label, output filename stem)
# These return a list of records spread across multiple pages.
PAGINATED_ENDPOINTS = [
    ("/cycle",            "cycles",   "cycles"),
    ("/recovery",         "recovery", "recovery"),
    ("/activity/sleep",   "sleep",    "sleep"),
    ("/activity/workout", "workouts", "workouts"),
]

# Single-object endpoints: (API path, display label, output filename stem)
# These return one dict — no pagination needed, no CSV produced.
SINGLE_ENDPOINTS = [
    ("/user/profile/basic",    "profile",          "profile"),
    ("/user/measurement/body", "body measurement", "body_measurement"),
]


# ---------------------------------------------------------------------------
# WhoopClient
# ---------------------------------------------------------------------------

class WhoopClient:
    """
    Handles OAuth 2.0 authentication and all WHOOP API interactions.

    Typical usage:
        client = WhoopClient()
        if not client.access_token:
            client.authorize()      # opens browser, saves tokens
        data = client.fetch_all()   # fetches everything from the API
        client.save_data(data)      # writes JSON + CSV to whoop_data/
    """

    def __init__(self):
        load_dotenv()  # reads .env file into environment variables

        self.client_id     = os.environ["WHOOP_CLIENT_ID"]
        self.client_secret = os.environ["WHOOP_CLIENT_SECRET"]
        self.redirect_uri  = os.environ["WHOOP_REDIRECT_URI"]

        # Create the data directory before anything tries to read/write tokens.
        # parents=True creates intermediate dirs; exist_ok=True is a no-op if it exists.
        DATA_DIR.mkdir(parents=True, exist_ok=True)

        # Token state — populated by authorize() or loaded from a previous run.
        self.access_token  = None
        self.refresh_token = None
        self.obtained_at   = None  # epoch seconds when this access token was issued

        self._load_tokens()

    # ------------------------------------------------------------------
    # Authorization (first-time setup)
    # ------------------------------------------------------------------

    def authorize(self):
        """
        Run the OAuth 2.0 Authorization Code flow.

        Opens your browser to WHOOP's login page, then spins up a one-shot
        local HTTP server on port 8080 to automatically capture the redirect.
        No manual URL pasting required.
        """
        # Generate a random, unguessable value for CSRF protection.
        # WHOOP will echo this back in the redirect — we verify it matches.
        state = secrets.token_urlsafe(32)

        # Build the URL that takes the user to WHOOP's authorization page.
        params = {
            "response_type": "code",
            "client_id":     self.client_id,
            "redirect_uri":  self.redirect_uri,
            "scope":         SCOPES,
            "state":         state,
        }
        auth_url = f"{AUTH_URL}?{urlencode(params)}"

        # This dict is populated by the HTTP handler when Chrome hits /callback.
        captured = {}

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            """Handles the single redirect request from WHOOP after authorization."""

            def do_GET(self):
                # Parse the query string from the redirect URL, e.g.:
                # GET /callback?code=ABC&state=XYZ
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                captured["code"]  = qs.get("code",  [None])[0]
                captured["state"] = qs.get("state", [None])[0]
                captured["error"] = qs.get("error", [None])[0]

                # Send a friendly success page back to the browser.
                self.send_response(200)
                self.send_header("Content-type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<html><body style='font-family:sans-serif;text-align:center;padding:60px'>"
                    b"<h2>Authorization successful!</h2>"
                    b"<p>You can close this tab and return to your terminal.</p>"
                    b"</body></html>"
                )

            def log_message(self, format, *args):
                pass  # suppress default server access logs in the terminal

        # Start the local server BEFORE opening the browser so we're ready
        # to catch the redirect the instant Chrome follows it.
        server = http.server.HTTPServer(("localhost", 8080), CallbackHandler)
        server.timeout = 120  # give the user up to 2 minutes to approve

        print("\n[1/2] Opening your browser to WHOOP's authorization page...")
        print("      If it doesn't open automatically, visit this URL manually:\n")
        print(f"      {auth_url}\n")
        webbrowser.open(auth_url)

        print("[2/2] Waiting for you to approve access in the browser...")
        print("      (You have 2 minutes)\n")

        try:
            server.handle_request()  # blocks until Chrome hits localhost:8080/callback
        finally:
            server.server_close()    # always release the port, even on error

        # Check what we captured from the redirect.
        if captured.get("error"):
            raise RuntimeError(f"Authorization failed: {captured['error']}")

        if not captured.get("code"):
            raise RuntimeError(
                "Timed out waiting for the browser redirect.\n"
                "Try running the script again and approve access within 2 minutes."
            )

        # CSRF check: the state we sent must exactly match what came back.
        if captured["state"] != state:
            raise ValueError(
                "State parameter mismatch!\n"
                "The 'state' value in the redirect doesn't match what we sent.\n"
                "This could indicate a CSRF attack. Please try again."
            )

        print("      Authorization received! Exchanging code for tokens...")
        self._exchange_code(captured["code"])
        print("      Done! Tokens saved. Future runs won't need browser authorization.\n")

    def _exchange_code(self, code: str):
        """POST the one-time authorization code to get access + refresh tokens."""
        resp = requests.post(TOKEN_URL, data={
            "grant_type":    "authorization_code",
            "code":          code,
            "redirect_uri":  self.redirect_uri,
            "client_id":     self.client_id,
            "client_secret": self.client_secret,
        })
        resp.raise_for_status()
        self._save_tokens(resp.json())

    # ------------------------------------------------------------------
    # Token management
    # ------------------------------------------------------------------

    def _save_tokens(self, token_data: dict):
        """
        Persist the full token response to tokens.json.

        We save the *entire* response dict (not just the access token) because
        WHOOP may rotate the refresh token on every refresh. Saving only the
        access token is a common bug that breaks the next auto-refresh.
        """
        token_data["obtained_at"] = time.time()  # epoch seconds, used for expiry math
        TOKEN_FILE.write_text(json.dumps(token_data, indent=2))

        self.access_token  = token_data["access_token"]
        self.refresh_token = token_data["refresh_token"]
        self.obtained_at   = token_data["obtained_at"]

    def _load_tokens(self):
        """Load previously saved tokens from disk (no-op if file doesn't exist)."""
        if not TOKEN_FILE.exists():
            return
        data = json.loads(TOKEN_FILE.read_text())
        self.access_token  = data.get("access_token")
        self.refresh_token = data.get("refresh_token")
        self.obtained_at   = data.get("obtained_at")

    def _refresh_tokens(self):
        """
        Exchange the refresh token for a new access token.

        WHOOP requires the 'offline' scope in the refresh request body —
        this is a known quirk of their OAuth implementation. Without it,
        the refresh may fail or return a token with reduced permissions.
        """
        print("  [auth] Access token expired — refreshing...")
        resp = requests.post(TOKEN_URL, data={
            "grant_type":    "refresh_token",
            "refresh_token": self.refresh_token,
            "client_id":     self.client_id,
            "client_secret": self.client_secret,
            "scope":         "offline",  # required by WHOOP's refresh endpoint
        })
        resp.raise_for_status()
        self._save_tokens(resp.json())  # saves the full response, including any new refresh token
        print("  [auth] Token refreshed successfully.")

    def _refresh_if_needed(self):
        """Proactively refresh the access token if it's 50+ minutes old."""
        if self.obtained_at is None:
            return
        age_minutes = (time.time() - self.obtained_at) / 60
        if age_minutes >= 50:
            self._refresh_tokens()

    # ------------------------------------------------------------------
    # HTTP request layer
    # ------------------------------------------------------------------

    def _request(self, path: str, params: dict = None) -> dict:
        """
        Make an authenticated GET request to the WHOOP API.

        Handles two error cases automatically:
          - 401 Unauthorized: refreshes the access token and retries once.
          - 429 Too Many Requests: waits for the Retry-After duration, then retries.
        """
        self._refresh_if_needed()

        url     = f"{API_BASE}{path}"
        headers = {"Authorization": f"Bearer {self.access_token}"}

        resp = requests.get(url, headers=headers, params=params)

        # Rate-limited: wait for the server-specified backoff window, then retry.
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 60))
            print(f"  [rate limit] Too many requests. Waiting {retry_after}s...")
            time.sleep(retry_after)
            resp = requests.get(url, headers=headers, params=params)

        # Token may have expired mid-session (e.g., a long export). Refresh and retry.
        if resp.status_code == 401:
            print("  [auth] Received 401 — refreshing token and retrying...")
            self._refresh_tokens()
            headers["Authorization"] = f"Bearer {self.access_token}"
            resp = requests.get(url, headers=headers, params=params)

        resp.raise_for_status()  # raises an exception for any remaining 4xx/5xx errors
        return resp.json()

    # ------------------------------------------------------------------
    # Pagination
    # ------------------------------------------------------------------

    def _paginate(self, path: str, label: str) -> list:
        """
        Fetch all records from a paginated WHOOP endpoint.

        WHOOP uses cursor-based pagination: each response contains a 'next_token'
        field. We pass it as 'nextToken' in the next request. When 'next_token'
        is absent or null, we've fetched everything.

        Args:
            path:  The API path, e.g. "/cycle"
            label: Human-readable name for progress output, e.g. "cycles"

        Returns:
            A flat list of all records across all pages.
        """
        all_records = []
        next_token  = None
        page        = 1

        print(f"\nFetching {label}...")

        while True:
            params = {"limit": 25}
            if next_token:
                params["nextToken"] = next_token

            data    = self._request(path, params=params)
            records = data.get("records", [])

            all_records.extend(records)
            print(f"  Page {page}: {len(records)} records (total so far: {len(all_records)})")

            next_token = data.get("next_token")
            if not next_token:
                break  # no more pages to fetch

            page += 1
            time.sleep(0.3)  # polite delay — API limit is 100 req/min, 10,000/day

        print(f"  Done — {len(all_records)} {label} total.")
        return all_records

    # ------------------------------------------------------------------
    # Data fetching
    # ------------------------------------------------------------------

    def fetch_all(self) -> dict:
        """
        Fetch all personal WHOOP data from the API.

        Returns:
            A dict keyed by endpoint name, e.g.:
            {
                "cycles":           [...],   # list of records
                "recovery":         [...],
                "sleep":            [...],
                "workouts":         [...],
                "profile":          {...},   # single dict
                "body_measurement": {...},
            }
        """
        if not self.access_token:
            raise RuntimeError("Not authorized. Call authorize() first.")

        result = {}

        # Paginated endpoints return a list of records across many pages.
        for path, label, key in PAGINATED_ENDPOINTS:
            result[key] = self._paginate(path, label)

        # Single-object endpoints return one dict — just one request each.
        for path, label, key in SINGLE_ENDPOINTS:
            print(f"\nFetching {label}...")
            result[key] = self._request(path)
            print("  Done.")

        return result

    # ------------------------------------------------------------------
    # Data export
    # ------------------------------------------------------------------

    @staticmethod
    def _to_csv(records: list, filepath: Path):
        """
        Flatten a list of nested dicts and write to a CSV file.

        pd.json_normalize flattens nested dicts using underscores, e.g.:
            {"score": {"strain": 5.3}} → column "score_strain" with value 5.3

        Any remaining list values are serialized as JSON strings so they
        can be stored in a single CSV cell.
        """
        df = pd.json_normalize(records, sep="_")

        # Convert any list-type cells to JSON strings (e.g., zone arrays).
        for col in df.columns:
            df[col] = df[col].apply(
                lambda x: json.dumps(x) if isinstance(x, list) else x
            )

        df.to_csv(filepath, index=False)

    def save_data(self, data: dict):
        """
        Write all fetched data to disk inside whoop_data/.

        Paginated endpoints (lists of records):
            → saved as both .json (full fidelity) and .csv (flat, analysis-ready)

        Single-object endpoints (one dict):
            → saved as .json only (a one-row CSV for a profile object isn't useful)
        """
        print("\nSaving data to disk...")

        paginated_keys = {key for _, _, key in PAGINATED_ENDPOINTS}

        for key, value in data.items():
            json_path = DATA_DIR / f"{key}.json"

            if key in paginated_keys:
                # Raw JSON preserves the full nested structure.
                json_path.write_text(json.dumps(value, indent=2))

                # Flattened CSV is easier to load into pandas, Excel, etc.
                csv_path = DATA_DIR / f"{key}.csv"
                self._to_csv(value, csv_path)

                print(f"  {key}: {json_path.name} + {csv_path.name}  ({len(value)} records)")
            else:
                # Single objects — JSON only.
                json_path.write_text(json.dumps(value, indent=2))
                print(f"  {key}: {json_path.name}")

        print(f"\nAll files written to  {DATA_DIR}/")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    print("=" * 60)
    print("  WHOOP Data Export")
    print("=" * 60)

    client = WhoopClient()

    # If we have no saved tokens, run the browser-based authorization flow.
    if not client.access_token:
        print("\nNo saved tokens found — starting first-time authorization...")
        client.authorize()

    # Pull all data from the API.
    data = client.fetch_all()

    # Write everything to whoop_data/.
    client.save_data(data)

    print("\nExport complete!")
    print(f"Your data is in the  '{DATA_DIR}/'  folder.")


if __name__ == "__main__":
    main()
