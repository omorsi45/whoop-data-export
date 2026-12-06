<div align="center">

# WHOOP Data Export & Analysis

**Export your complete personal WHOOP history to JSON and CSV using the WHOOP Developer API, then run a suite of exploratory analyses on it.**

</div>

---

Two scripts:

- **`whoop_export.py`** — authenticates with WHOOP (OAuth 2.0) and downloads all your data.
- **`analysis.py`** — reads the exported CSVs and prints summaries: strain vs recovery, sleep quality, workout patterns, physiological anomalies, and long-term trends.

## What Gets Exported

| File | Format | Description |
|------|--------|-------------|
| `cycles.json` / `cycles.csv` | list | Daily WHOOP cycles (strain, kilojoules, heart rate) |
| `recovery.json` / `recovery.csv` | list | Daily recovery scores (HRV, RHR, SpO2, skin temp) |
| `sleep.json` / `sleep.csv` | list | Sleep sessions (stages, duration, performance score) |
| `workouts.json` / `workouts.csv` | list | Workout sessions (sport, strain, zone durations) |
| `profile.json` | single | Your WHOOP profile (name, email, etc.) |
| `body_measurement.json` | single | Height, weight, max heart rate |
| `tokens.json` | auth | OAuth tokens — **never share this file** |

All files are written to the `whoop_data/` folder. **That whole folder is gitignored** — your personal health data and OAuth tokens are created locally and never committed.

---

## Setup

### Step 1 — Get WHOOP API credentials

Create an app in the [WHOOP developer portal](https://developer.whoop.com). You'll receive a **Client ID** and a **Client Secret**. Set the app's redirect URI to exactly:

```
http://localhost:8080/callback
```

### Step 2 — Configure your credentials

Copy `env.example` to `.env` and fill in your own values:

```
WHOOP_CLIENT_ID=your_client_id_here
WHOOP_CLIENT_SECRET=your_client_secret_here
WHOOP_REDIRECT_URI=http://localhost:8080/callback
```

`.env` is gitignored — your secret stays out of version control.

### Step 3 — Create a virtual environment

A virtual environment keeps the project's dependencies isolated from your system Python.

```bash
python -m venv venv
```

### Step 4 — Activate the virtual environment

**Windows (PowerShell):**
```powershell
venv\Scripts\Activate.ps1
```

**Windows (Command Prompt):**
```cmd
venv\Scripts\activate.bat
```

**macOS / Linux:**
```bash
source venv/bin/activate
```

You'll see `(venv)` in your prompt when it's active.

### Step 5 — Install dependencies

```bash
pip install -r requirements.txt
```

---

## Running the Export

```bash
python whoop_export.py
```

### First run — browser authorization

The script needs your permission to access your WHOOP data. On the first run:

1. Your browser opens to WHOOP's authorization page automatically.
2. Log in and click **Authorize** to grant access.
3. WHOOP redirects to `http://localhost:8080/callback`, where the script is running a one-shot local server. It captures the response automatically and shows an **"Authorization successful!"** page in your browser.
4. Return to the terminal — the export continues on its own. No manual URL copying required.

Your tokens are saved to `whoop_data/tokens.json`. You won't need to authorize again unless you delete that file.

### Subsequent runs

The script reuses saved tokens and automatically refreshes them when they're about to expire. No browser interaction needed.

---

## Analyzing Your Data

Once the export has run, analyze it with:

```bash
python analysis.py
```

This reads the CSVs in `whoop_data/` and prints sections including:

- **Strain vs next-day recovery** — correlation and high/low-strain comparisons
- **Sleep** — debt, efficiency, consistency, and stage breakdowns (REM / deep / cycle count)
- **Workouts** — day-of-week patterns, sport distribution, timing effects
- **Anomalies** — HRV, skin temperature, respiratory rate, and recovery crashes
- **Long-term trends** — monthly recovery, autocorrelation, and seasonality

If you haven't run the export yet, the script tells you to do that first.

---

## How It Works (for learning)

The export script is organized around a single `WhoopClient` class:

| Method | What it does |
|--------|-------------|
| `authorize()` | Runs the OAuth 2.0 browser flow, captures the redirect, exchanges the code for tokens |
| `_exchange_code()` | POSTs the one-time code to get access + refresh tokens |
| `_save_tokens()` | Writes the full token response to disk (including any rotated refresh token) |
| `_load_tokens()` | Reads saved tokens at startup so you don't re-authorize every time |
| `_refresh_tokens()` | Uses the refresh token to get a new access token when it expires |
| `_refresh_if_needed()` | Checks token age (50-minute threshold) and refreshes proactively |
| `_request()` | Authenticated GET with automatic 401 retry and 429 backoff |
| `_paginate()` | Loops through cursor-based pages, prints progress, applies polite delay |
| `fetch_all()` | Calls all six endpoints and returns everything as a dict |
| `_to_csv()` | Flattens nested JSON into a flat table using `pd.json_normalize` |
| `save_data()` | Writes JSON + CSV for list endpoints, JSON-only for single-object endpoints |

### OAuth 2.0 flow in plain English

1. We generate a random **state** value (CSRF protection).
2. We open your browser to WHOOP's authorization server with your `client_id`, `redirect_uri`, and `scope`.
3. You log in and approve. WHOOP redirects your browser to `http://localhost:8080/callback?code=XYZ&state=ABC`.
4. A one-shot local HTTP server on port 8080 captures that redirect automatically and verifies the `state` matches what we sent (catches CSRF attacks and copy/paste mistakes).
5. We POST the `code` to WHOOP's token endpoint to get an **access token** (short-lived, ~60 min) and a **refresh token** (long-lived).
6. All API calls use the access token in the `Authorization: Bearer <token>` header.
7. When the access token is near expiry, we POST the refresh token to get a new pair.

---

## Rate Limits

- 100 requests per minute
- 10,000 requests per day

The script adds a 0.3-second delay between paginated requests and respects `Retry-After` headers on 429 responses. You have plenty of headroom for a full export.

---

## Security Notes

- **Never commit `.env` or anything in `whoop_data/`.** Both are in `.gitignore`. The `whoop_data/` folder holds your OAuth tokens *and* your personal health history.
- `tokens.json` contains credentials that give full read access to your WHOOP account. Treat it like a password.
- The `state` parameter in the OAuth flow protects against CSRF attacks — the script will refuse to proceed if it doesn't match.
