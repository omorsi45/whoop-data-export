# Codebase Audit — WHOOP Data Export & Analysis

Scope: `whoop_export.py` (461 lines), `analysis.py` (403 lines), `requirements.txt`, `env.example`, `.gitignore`.
Date: 2026-07-09.

Overall: this is a well-documented, well-scoped personal tool. The OAuth flow gets the important
things right (CSRF `state` check, localhost-only callback binding, full token-response persistence,
secrets and health data gitignored). The findings below are ordered by severity within each category.

---

## 1. 🚨 Critical Bugs & Runtime Errors

### 1.1 Expired/revoked refresh token crashes the export with no recovery path
**File:** `whoop_export.py:237-245` (`_refresh_tokens`) and `whoop_export.py:445-450` (`main`)

`main()` only runs the browser flow when there is *no* saved access token. If `tokens.json` exists
but the refresh token has expired or been revoked, `_refresh_tokens()` gets a 400/401 from WHOOP and
`resp.raise_for_status()` propagates an unhandled `HTTPError`. The user's only remedy is to know to
manually delete `whoop_data/tokens.json`.

**Fix — detect the rejected refresh and fall back to re-authorization:**

```python
class TokenRefreshError(RuntimeError):
    """Refresh token was rejected — full re-authorization is required."""


def _refresh_tokens(self):
    print("  [auth] Access token expired — refreshing...")
    resp = requests.post(TOKEN_URL, data={...}, timeout=30)
    if resp.status_code in (400, 401):
        raise TokenRefreshError(
            f"WHOOP rejected the refresh token ({resp.status_code}): {resp.text}"
        )
    resp.raise_for_status()
    self._save_tokens(resp.json())


# in main():
if not client.access_token:
    client.authorize()
try:
    data = client.fetch_all()
except TokenRefreshError:
    print("\nSaved tokens are no longer valid — starting browser re-authorization...")
    client.authorize()
    data = client.fetch_all()
```

### 1.2 `KeyError` if a token refresh response omits `refresh_token`
**File:** `whoop_export.py:215-217` (`_save_tokens`)

The OAuth 2.0 spec (RFC 6749 §6) says the server *MAY* omit `refresh_token` in a refresh response,
in which case the client keeps the old one. `token_data["refresh_token"]` raises `KeyError` in that
case, *after* the truncated response has already been written to `tokens.json` — leaving the file
without a refresh token and silently breaking every future run.

**Fix — merge with the existing token before persisting:**

```python
def _save_tokens(self, token_data: dict):
    token_data["obtained_at"] = time.time()
    # Keep the old refresh token if the server didn't rotate it (RFC 6749 §6).
    token_data.setdefault("refresh_token", self.refresh_token)

    self.access_token  = token_data["access_token"]
    self.refresh_token = token_data["refresh_token"]
    self.obtained_at   = token_data["obtained_at"]
    TOKEN_FILE.write_text(json.dumps(token_data, indent=2))
```

### 1.3 No timeouts on any HTTP request — the script can hang forever
**File:** `whoop_export.py:190, 237, 273, 280, 287`

None of the `requests.post` / `requests.get` calls pass `timeout=`. `requests` waits indefinitely
by default, so a stalled connection mid-export (WHOOP hiccup, flaky Wi-Fi) hangs the process with
no error and no way to distinguish "slow page" from "dead".

**Fix:** add `timeout=30` to every call (see the `Session` refactor in §3.1, which centralizes this).

### 1.4 A stray browser request (e.g. `/favicon.ico`) consumes the one-shot callback server
**File:** `whoop_export.py:125-132, 162`

`server.handle_request()` handles exactly **one** request, and `do_GET` doesn't check the path.
If the browser sends any request to port 8080 before the OAuth redirect (favicon probe, a
speculative prefetch, another tab), that request wins: `captured` is filled with `None`s, the server
shuts down, and the user gets "Timed out waiting for the browser redirect" even though they
approved access. The handler also unconditionally renders "Authorization successful!" — including
when WHOOP redirected back with `error=access_denied`.

**Fix — validate the path, loop until the real callback arrives, and render honestly:**

```python
callback_path = urlparse(self.redirect_uri).path or "/"

class CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != callback_path:          # ignore favicon.ico etc.
            self.send_response(404)
            self.end_headers()
            return
        qs = parse_qs(parsed.query)
        captured["code"]  = qs.get("code",  [None])[0]
        captured["state"] = qs.get("state", [None])[0]
        captured["error"] = qs.get("error", [None])[0]

        ok = captured["code"] and not captured["error"]
        self.send_response(200 if ok else 400)
        self.send_header("Content-type", "text/html")
        self.end_headers()
        msg = ("Authorization successful!" if ok
               else f"Authorization failed: {captured['error'] or 'no code returned'}")
        self.wfile.write(f"<html><body><h2>{msg}</h2></body></html>".encode())

# replace the single handle_request() with a deadline loop:
deadline = time.time() + 120
server.timeout = 5
try:
    while time.time() < deadline and "code" not in captured and "error" not in captured:
        server.handle_request()
finally:
    server.server_close()
```

### 1.5 `analysis.py` crashes on an empty export file (`EmptyDataError`)
**File:** `analysis.py:38-41`; root cause `whoop_export.py:378-397` (`_to_csv`)

`pd.json_normalize([])` produces a dataframe with zero columns, so `_to_csv` writes a file
containing a single newline. `pd.read_csv` on that file raises
`pandas.errors.EmptyDataError: No columns to parse from file` — verified. Any user with no
workouts (or a brand-new WHOOP account) exports fine, then `analysis.py` crashes on line 41.
Even with a non-empty file, every downstream column access (`workouts["sport_name"]`, etc.)
assumes columns exist.

**Fix — a tolerant loader (and skip empty CSVs at export time):**

```python
# analysis.py
def load_csv(name: str) -> pd.DataFrame:
    try:
        return pd.read_csv(DATA_DIR / name)
    except pd.errors.EmptyDataError:
        print(f"Note: {name} contains no records — related sections will be skipped.")
        return pd.DataFrame()

workouts = load_csv("workouts.csv")
if workouts.empty:
    print("No workouts — skipping workout sections.")
```

```python
# whoop_export.py::_to_csv
if not records:
    print(f"  (no records — skipping {filepath.name})")
    return
```

Related: `analysis.py:234-237` divides by `total = len(workouts)` — a plain Python `int`, so zero
workouts is a hard `ZeroDivisionError` (unlike `analysis.py:131`, where the numpy division merely
prints `inf`). Guard with `if total:`.

### 1.6 Sleep↔recovery joins on mismatched date semantics — silently wrong statistics
**File:** `analysis.py:272, 286, 330, 355, 382, 391, 400`

Seven analyses join `sleep` to `recovery` on `date`, but the two columns mean different things:

- `sleep["date"]` = the **UTC start date** of the sleep (`analysis.py:52`). A Montreal bedtime of
  8 pm or later (UTC−4/−5) is already the *next* day in UTC.
- `recovery["date"]` = the UTC date of `created_at` (`analysis.py:45`) — the morning **after** that
  sleep.

So for early-ish bedtimes, a night's sleep is paired with the *previous* morning's recovery, and the
pairing flips depending on bedtime and timezone. Every "sleep X vs recovery" result (efficiency
bins, REM %, SWS %, cycle count, bedtime, respiratory-rate spike) is computed on partially
misaligned rows.

**Fix — join on the actual foreign key.** WHOOP v2 recovery records carry `sleep_id`; sleep records
carry `id`. This makes the join exact and timezone-proof:

```python
nightly_rec = sleep[sleep["nap"] == False].merge(
    recovery, left_on="id", right_on="sleep_id", suffixes=("", "_rec")
)
```

(If `sleep_id` is unavailable, derive the date from the sleep's **local wake-up time** instead:
`sleep["date"] = (sleep["end"] + pd.to_timedelta(offset_min, unit="m")).dt.date`.)

### 1.7 Bedtime analysis uses UTC hours, not local time
**File:** `analysis.py:354`

`bt_norm` is built from `start_dt`, which is UTC with the tzinfo stripped (`analysis.py:50`). Every
other timing analysis (padel `analysis.py:98`, workout day-of-week `analysis.py:177`) correctly
applies `timezone_offset` first; this one doesn't. For Montreal (UTC−4/−5) the entire bedtime
histogram is shifted 4–5 hours, and the `hour < 12` wrap-around heuristic then misclassifies rows.

**Fix:**

```python
nightly["offset_min"]  = nightly["timezone_offset"].apply(parse_offset_minutes)
nightly["local_start"] = nightly["start"] + pd.to_timedelta(nightly["offset_min"], unit="m")
h = nightly["local_start"].dt.hour + nightly["local_start"].dt.minute / 60
nightly["bt_norm"] = h + np.where(nightly["local_start"].dt.hour < 12, 24, 0)
```

### 1.8 `parse_offset_minutes` treats unsigned offsets as negative and crashes on `Z`
**File:** `analysis.py:59-68`

`sign = 1 if s.startswith("+") else -1` means an offset serialized without a sign (`"04:00"`) is
silently negated, and `"Z"` (a legal UTC designator) raises `ValueError` on `int("Z")`.

**Fix:**

```python
import re

def parse_offset_minutes(offset_str):
    """Convert '+HH:MM' / '-HH:MM' / 'Z' to total minutes east of UTC."""
    if pd.isna(offset_str):
        return 0
    s = str(offset_str).strip()
    if s.upper() == "Z":
        return 0
    m = re.fullmatch(r"([+-]?)(\d{1,2}):?(\d{2})?", s)
    if not m:
        return 0
    sign = -1 if m.group(1) == "-" else 1
    return sign * (int(m.group(2)) * 60 + int(m.group(3) or 0))
```

### 1.9 Autocorrelation ignores calendar gaps
**File:** `analysis.py:346-349`

`rs3.autocorr(lag=k)` correlates row *i* with row *i+k*, but the recovery series has missing days
(device off, travel). With gaps, "lag 7" is not "7 days" — the weekly-cycle interpretation is wrong.

**Fix — reindex to a daily calendar so lags are true days:**

```python
rec_daily = (
    recovery.assign(d=pd.to_datetime(recovery["date"]))
            .set_index("d")["score_recovery_score"]
            .asfreq("D")            # inserts NaN for missing days
)
for lag in [1, 2, 3, 4, 5, 6, 7, 8, 14, 21, 28]:
    print(f"  lag {lag:>2}d: r={rec_daily.autocorr(lag=lag):.3f}")
```

### 1.10 `Retry-After` parsing can crash; consecutive 429s are unhandled
**File:** `whoop_export.py:276-280`

`Retry-After` may legally be an HTTP-date (`Wed, 09 Jul 2026 ...`), which makes `int(...)` raise
`ValueError` mid-export. A second consecutive 429 also falls through to `raise_for_status()`.

**Fix:**

```python
def _retry_after_seconds(resp) -> int:
    try:
        return min(int(resp.headers.get("Retry-After", "60")), 300)
    except ValueError:
        return 60  # header was an HTTP-date; use a sane default
```

(and see §3.1 for turning the single retry into a small bounded loop.)

---

## 2. 🔒 Security Vulnerabilities

### 2.1 `tokens.json` written world-readable and non-atomically
**File:** `whoop_export.py:213`

`TOKEN_FILE.write_text(...)` creates the file with the default umask (typically `0644`), so any
local user can read credentials that grant full read access to the account's health history. The
write is also non-atomic: a crash mid-write leaves a corrupted `tokens.json`, and
`json.loads` in `_load_tokens` (`whoop_export.py:223`) then crashes every subsequent run.

**Fix — owner-only permissions + atomic replace, and tolerate corruption on load:**

```python
def _save_tokens(self, token_data: dict):
    ...
    tmp = TOKEN_FILE.with_suffix(".tmp")
    tmp.touch(mode=0o600, exist_ok=True)
    tmp.write_text(json.dumps(token_data, indent=2))
    tmp.replace(TOKEN_FILE)          # atomic on POSIX and Windows

def _load_tokens(self):
    if not TOKEN_FILE.exists():
        return
    try:
        data = json.loads(TOKEN_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        print(f"Warning: {TOKEN_FILE} is unreadable/corrupted — re-authorization needed.")
        return
    ...
```

### 2.2 No PKCE on the authorization-code flow
**File:** `whoop_export.py:110-117, 188-198`

This is a native/CLI app performing the OAuth code flow through a loopback redirect. RFC 8252 and
current OAuth BCP require PKCE (RFC 7636) for such clients: without it, any process that manages to
observe the redirect (another app racing for the port, a browser extension) can exchange the code —
the `state` check stops CSRF but not code interception. WHOOP accepts standard OAuth parameters;
adding PKCE is cheap and strictly hardens the flow:

```python
import base64, hashlib

verifier  = secrets.token_urlsafe(64)
challenge = base64.urlsafe_b64encode(
    hashlib.sha256(verifier.encode()).digest()
).rstrip(b"=").decode()

params = {..., "code_challenge": challenge, "code_challenge_method": "S256"}
# and in _exchange_code():
data = {..., "code_verifier": verifier}
```

### 2.3 Unpinned dependencies (supply-chain / reproducibility risk)
**File:** `requirements.txt:1-4`

All four dependencies are unpinned, so every fresh install pulls whatever is newest — including a
compromised or breaking release. Notably, `requests < 2.32.4` is affected by CVE-2024-47081
(`.netrc` credential leak to third-party hosts); nothing here guarantees a patched version.

**Fix:**

```
requests>=2.32.4,<3
pandas>=2.2,<3
numpy>=1.26,<3
python-dotenv>=1.0,<2
```

### 2.4 Callback server accepts any path (defense-in-depth)
**File:** `whoop_export.py:125-132`

Covered functionally in §1.4, but it is also a (minor) security issue: any local request to
`localhost:8080` during the window is treated as the OAuth callback. The `state` check downstream
saves you, but rejecting non-`/callback` paths (§1.4 fix) removes the ambiguity entirely. Binding to
`"localhost"` rather than `0.0.0.0` is already correct — keep it.

**What's already done right:** CSRF `state` with `secrets.token_urlsafe` (`whoop_export.py:107`),
`.env` + `whoop_data/` gitignored, tokens never printed, HTTPS-only endpoints, full token-response
persistence to survive refresh-token rotation.

---

## 3. ⚡ Performance Bottlenecks

### 3.1 New TCP + TLS handshake for every API request
**File:** `whoop_export.py:190, 237, 273, 280, 287`

Module-level `requests.get/post` creates a fresh connection each call. A multi-year export is
hundreds of paginated requests; each pays a full TLS handshake (~100–300 ms). A `requests.Session`
reuses the connection and roughly halves wall-clock time on the network side — and gives one place
to set the timeout. This also collapses the duplicated 429/401 retry branches into one bounded loop:

```python
def __init__(self):
    ...
    self._session = requests.Session()
    self._timeout = 30

def _request(self, path: str, params: dict = None) -> dict:
    self._refresh_if_needed()
    url = f"{API_BASE}{path}"
    for attempt in range(3):
        headers = {"Authorization": f"Bearer {self.access_token}"}
        resp = self._session.get(url, headers=headers, params=params,
                                 timeout=self._timeout)
        if resp.status_code == 429:
            wait = _retry_after_seconds(resp)
            print(f"  [rate limit] Waiting {wait}s...")
            time.sleep(wait)
            continue
        if resp.status_code == 401 and attempt == 0:
            print("  [auth] 401 — refreshing token and retrying...")
            self._refresh_tokens()
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()
```

### 3.2 O(n·m) linear scan per row in `days_since`
**File:** `analysis.py:308-315`

`days_since` rebuilds and scans the full workout-date list for every recovery row —
O(rows × workouts). Irrelevant at hundreds of rows, painful at years of data, and one line with
`np.searchsorted` on the already-sorted dates:

```python
wo = np.array(wo_dates)                                   # already sorted
idx = np.searchsorted(wo, rs["date"].to_numpy(), side="left") - 1
rs["days_since_wo"] = [
    (d - wo[i]).days if i >= 0 else np.nan
    for d, i in zip(rs["date"], idx)
]
```

### 3.3 The same sleep↔recovery merge is recomputed six times
**File:** `analysis.py:272, 330, 355, 382, 391, 400`

`nm2`, `nm4`, `nm5`, `nm6`, `nm7`, and `m` each re-merge `nightly`/`sleep` with `recovery` on the
same key. Merge once (with the corrected key from §1.6) and reuse:

```python
nightly_rec = nightly.merge(
    recovery[["sleep_id", "score_recovery_score", "score_hrv_rmssd_milli"]],
    left_on="id", right_on="sleep_id",
)
# eff_b / bt_30 / rem_b / sws_b / cyc_count all become columns of nightly_rec
```

### 3.4 Per-cell `apply` over every column in `_to_csv`
**File:** `whoop_export.py:392-395`

The list-to-JSON conversion runs a Python-level lambda over every cell of every column, including
purely numeric ones. Restrict it to `object` columns:

```python
for col in df.columns[df.dtypes == object]:
    df[col] = df[col].map(lambda x: json.dumps(x) if isinstance(x, list) else x)
```

---

## 4. 🛠️ Code Quality & Architecture

### 4.1 `analysis.py` is a 400-line flat script with no functions
**File:** `analysis.py` (whole file)

All ~25 analyses run at import time in one shared global namespace (`m`, `m2`, `nm2`…`nm7`, `rs`,
`rs3`). Consequences: no way to run one section, no way to test anything, name collisions
(`padel["date"]` is *local* date at `analysis.py:100` while every other frame's `date` is UTC-based),
and a crash in section 3 kills sections 4–25. Restructure as:

```python
def load_data(data_dir: Path) -> dict[str, pd.DataFrame]: ...
def add_local_time(df: pd.DataFrame) -> pd.DataFrame: ...   # shared offset logic

def strain_vs_next_day_recovery(cycles, recovery): ...
def sleep_debt(sleep): ...
# ... one function per section ...

SECTIONS = [strain_vs_next_day_recovery, sleep_debt, ...]

def main():
    data = load_data(DATA_DIR)
    for section in SECTIONS:
        try:
            section(**data)
        except Exception as e:                 # one bad section shouldn't kill the run
            print(f"  [skipped: {type(e).__name__}: {e}]")

if __name__ == "__main__":
    main()
```

This also removes the duplicated offset/local-time computation (`analysis.py:97-98` vs `176-177`
vs the missing one in §1.7).

### 4.2 Missing env vars produce a raw `KeyError`
**File:** `whoop_export.py:78-80`

A first-time user who hasn't created `.env` gets `KeyError: 'WHOOP_CLIENT_ID'` and a traceback.

```python
missing = [k for k in ("WHOOP_CLIENT_ID", "WHOOP_CLIENT_SECRET", "WHOOP_REDIRECT_URI")
           if not os.getenv(k)]
if missing:
    raise SystemExit(
        f"Missing environment variables: {', '.join(missing)}.\n"
        "Copy env.example to .env and fill in your WHOOP app credentials."
    )
```

### 4.3 Callback port hardcoded independently of the redirect URI
**File:** `whoop_export.py:150` vs `whoop_export.py:80`

The server binds `("localhost", 8080)` while the redirect URI comes from `.env`. If a user
registers `http://localhost:9090/callback`, the browser redirects into the void and the flow
silently times out. Derive both from one source of truth:

```python
parsed = urlparse(self.redirect_uri)
server = http.server.HTTPServer((parsed.hostname or "localhost",
                                 parsed.port or 80), CallbackHandler)
```

### 4.4 Token lifetime hardcoded at 50 minutes instead of using `expires_in`
**File:** `whoop_export.py:248-254`

The token response includes `expires_in`; the 50-minute magic number breaks silently if WHOOP ever
shortens token lifetimes.

```python
def _refresh_if_needed(self):
    if self.obtained_at is None:
        return
    lifetime = self.token_data.get("expires_in", 3600)   # saved in _save_tokens
    if time.time() - self.obtained_at >= lifetime - 300: # refresh 5 min early
        self._refresh_tokens()
```

### 4.5 Non-idiomatic boolean comparisons
**File:** `analysis.py:127, 140, 223, 271, 286, 329`

`sleep["nap"] == False` / `== True` works but is flagged by every linter (E712) and reads worse
than the idiomatic form. Also worth computing once instead of six times:

```python
main_sleep = sleep[~sleep["nap"]].copy()
naps       = sleep[sleep["nap"]]
```

### 4.6 `sys.stdout` replacement is fragile
**File:** `analysis.py:19`

Wrapping `sys.stdout.buffer` breaks when stdout has no `buffer` (some IDEs/notebooks) and detaches
the original wrapper. Python ≥3.7 has a supported API:

```python
sys.stdout.reconfigure(encoding="utf-8")
```

### 4.7 Minor
- `whoop_export.py:260`: mutable-ish default smell aside, `params: dict = None` should be
  `params: dict | None = None` for accurate typing.
- `whoop_export.py` uses `print` throughout; fine for a CLI, but the `logging` module would let
  users silence the per-page chatter (`analysis.py` output is the deliverable; the export's isn't).
- `analysis.py:291`: "day before crash" uses the previous **row**, which isn't the previous
  calendar day when there are gaps — same class of issue as §1.9.

---

## Suggested priority

1. §1.1 + §1.2 (token lifecycle — these *will* bite within weeks of normal use)
2. §1.6 + §1.7 (silently wrong analysis results)
3. §2.1 + §2.3 (token file permissions, pinned deps)
4. §1.3, §1.4, §1.5, §1.10 (robustness of the export loop)
5. §3.1 (Session) and §4.1 (analysis refactor) — best effort-to-value cleanups
