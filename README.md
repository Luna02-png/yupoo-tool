# Yupoo Tool — Hybrid Image Runner

A local Python service that reads product links from a Google Sheet, grabs the best product image from each link, and uploads it to a Google Drive folder. A companion Google Apps Script (`Code.gs`, which lives in the Sheet and is not in this folder) calls the runner and inserts the images into the Sheet.

It handles:

- **Yupoo albums**: password‑protected albums, hero‑image selection, variant grids
- **Yupoo category pages**: sample grid of products
- **Store / product pages**: Nike, StockX and other shops, with a dedicated StockX handler
- **Articles**: SneakerNews and others, via metadata (`og:image`) or a screenshot
- **Direct image URLs**

It can also use an optional local AI scorer (OpenCLIP, [ai_selector.py](ai_selector.py)) to rank candidate images. If the AI can't load, the rule‑based selector is used.

---

## How it works

```
Google Sheet ──(Apps Script button)──► POST http://127.0.0.1:8787/run
                                              │
                    yupoo_runner.py reads rows A:I via Sheets API
                                              │
           requests / Playwright (persistent Chromium profile) fetch image
                                              │
          normalize to Sheets-safe JPEG (≤1.7 MB, ≤950k px, edge ≤900px)
                                              │
                        upload to Drive folder (DRIVE_FOLDER_ID)
                                              │
              Apps Script inserts the image into the Sheet and writes the log
```

### Sheet layout (columns A–I)

| Col | Meaning |
|-----|---------|
| B | Link 1 |
| D | Album password (optional, for Yupoo) |
| E | Image for Link 1 |
| F | Log for Link 1 |
| G | Link 2 |
| H | Image for Link 2 |
| I | Log for Link 2 |

Only cells that start with `http` are processed. Image files on Drive are named after the URL: the Yupoo album key for Yupoo links, otherwise an MD5 hash of the URL (`<md5>.jpg`).

---

## Setup (Windows)

1. **Create a virtualenv and install the dependencies**

   ```powershell
   cd D:\Projects\yupoo_tool
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   python -m pip install openpyxl          # required, but not yet listed in requirements.txt
   python -m playwright install chromium
   ```

   `torch`, `torchvision` and `open_clip_torch` are only needed for the AI selector. They are large downloads. Without them the runner prints `[AI SELECTOR IMPORT WARN]` and carries on.

2. **Set up Google OAuth**
   - Put an OAuth *Desktop app* client file in this folder as `client_secret.json`.
   - The first time a Google API is called, a browser window opens so you can sign in. The token is saved to `token.json`.
   - Scopes: full Drive access and read‑only Sheets access. If you change the scopes, delete `token.json`.

3. **Edit the config** at the top of [yupoo_runner.py](yupoo_runner.py) (`# ================= CONFIG`):

   | Setting | Purpose |
   |---------|---------|
   | `RUNNER_TOKEN` | Shared secret. Every POST must include it, and it must match `Code.gs`. |
   | `PORT` | Default `8787`. The runner binds to `127.0.0.1` only. |
   | `GOOGLE_SHEET_ID` | The Sheet to read from |
   | `GOOGLE_SHEET_NAME` | Tab name. Leave empty to use the default tab. |
   | `DRIVE_FOLDER_ID` | Drive folder where images are uploaded |
   | `PROFILE_MAX_DAYS` | Number of days a saved browser login counts as "fresh" |
   | `DEBUG_SCREENSHOT` | Save debug screenshots of pages that fail |
   | `SNEAKERNEWS_MANUAL_VERIFY` | `True` = when SneakerNews is blocked, open a Chrome window so you can verify by hand |
   | `SNEAKERNEWS_VERIFY_TIMEOUT_SEC` | How long to wait for you to verify (default 300) |
   | `SNEAKERNEWS_CHROME_CHANNEL` | `"chrome"` = use installed Google Chrome; `""` = Playwright Chromium |

### SneakerNews (Cloudflare)

SneakerNews blocks plain `requests` with a 403 error. For these links the runner tries, in order:

1. Page HTML, then `og:image` metadata. These usually return 403.
2. **Hidden Google Chrome** using its own profile (`sneakernews_chrome_profile/`). This normally gets through Cloudflare and takes the article's lead image (`og:image` first).
3. The old Chromium fallbacks: browser metadata, hybrid profile and article screenshot.
4. **A visible Chrome window.** The console prints `🔐 SNEAKERNEWS CẦN XÁC THỰC`. Tick "Verify you are human" in the window. The runner saves the image automatically once the page loads, so you don't need to press ENTER. Closing the window skips that link.

`/manual-store-rows` also uses this visible Chrome window for SneakerNews links, and now handles both Link 1 (B) and Link 2 (G) in each row.

---

## Running

```powershell
.\.venv\Scripts\Activate.ps1
python yupoo_runner.py
```

The startup banner shows the Sheet and Drive IDs, the profile age, the cache sizes and whether the AI selector loaded. Leave this window open while you use the Sheet buttons (Smart Batch, Retry, Update selected rows, Export Excel).

Check that it's running:

```powershell
Invoke-RestMethod http://127.0.0.1:8787/health
Invoke-RestMethod http://127.0.0.1:8787/auth-test     # confirms the Google login works
```

### API

Every `POST` takes a JSON body with `"token": "<RUNNER_TOKEN>"`. Only one job runs at a time. A second request gets `429 runner busy`.

| Endpoint | Extra body fields | What it does |
|----------|-------------------|--------------|
| `GET /health` | — | Status, profile age, cache sizes, AI status |
| `GET /auth-test` | — | Returns the Google Drive user |
| `POST /run` | `"command": "yupoo_download_missing"` | Processes every link in the Sheet |
| `POST /retry-failed` | — | Re‑runs rows whose logs show a failure |
| `POST /run-rows` | `"rows": [5, 12]` | Processes only the listed rows |
| `POST /manual-login` | — | Opens a visible browser on the first Yupoo link so you can log in or unlock it |
| `POST /manual-login-row(s)` | `"row": 5` / `"rows": [...]` | Opens a visible browser for those Yupoo rows |
| `POST /manual-store-row(s)` | `"row": 5` / `"rows": [...]` | Same, for store or captcha pages |
| `POST /export-xlsx-with-images` | `"sheet_name"`, `"spreadsheet_id"` (optional) | Exports the Sheet to `.xlsx` with embedded images, uploads the file to Drive and returns a download link |
| `POST /clear-profile` | — | Deletes the saved browser profile, which logs you out of everything |
| `POST /clear-image-cache` | — | Clears `image_cache_map.json` |
| `POST /clear-ai-classification-cache` | — | Clears the AI score cache |
| `POST /clear-store-domain-cache` | — | Forgets which store domains are already unlocked |

Example (PowerShell):

```powershell
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8787/run-rows" `
  -ContentType "application/json" `
  -Body '{"token":"<RUNNER_TOKEN>","rows":[5,12]}'
```

After every run the console prints a summary, plus ready‑to‑paste `manual-login-rows` / `manual-store-rows` commands for the rows that failed. The same summary is saved to `temp_images/last_run.json`.

---

## Typical workflow

1. Start the runner.
2. In the Sheet, click **Smart Batch** (`/run`).
3. If Yupoo or store rows fail because of a login, captcha or lock page, paste the printed **manual** command. A visible browser opens. Unlock the page and let it finish. The login is saved in `yupoo_profile/`, and the domain is remembered, so later runs go through without help.
4. Click **Retry** (`/retry-failed`) or **Update selected rows** (`/run-rows`) for whatever is left.
5. If a row's log says **`⚠ CẦN EXPORT`** (the image is on Drive but Sheets wouldn't insert it), click **📤 Export Excel (.xlsx)**. The exported file embeds those images. See [README_PATCH.txt](README_PATCH.txt).

---

## Files

| Path | What it is |
|------|------------|
| [yupoo_runner.py](yupoo_runner.py) | The runner (Flask API and all download handlers) |
| [ai_selector.py](ai_selector.py) | Optional OpenCLIP image scorer (`ViT-B-32`, runs locally, CPU or CUDA) |
| [README_PATCH.txt](README_PATCH.txt) | Notes on the hybrid image / XLSX fallback patch (in Vietnamese) |
| `yupoo_runner_BACKUP.py` | Older version of the runner, kept for reference |
| `bot_domains.json` | List of domains (`sneakernews.com`). The current code doesn't read it. |
| `client_secret.json`, `token.json` | Google OAuth client and saved token (**secret**) |
| `service_account.json` | Google service‑account key (**secret**, not used by the runner) |
| `yupoo_profile/`, `yupoo_profile_meta.json` | Persistent Chromium profile and when it was saved |
| `sneakernews_chrome_profile/`, `sneakernews_chrome_ua.json` | Separate Chrome profile for SneakerNews, plus the User-Agent saved after a manual verify |
| `yupoo_domain_unlock_cache.json`, `store_domain_unlock_cache.json` | Domains already unlocked |
| `image_cache_map.json` | Map from URL to Drive filename, so finished links are skipped |
| `yupoo_ai_classification_cache.json` | Cached AI scores (keeps up to 8000 entries) |
| `temp_images/` | Local image working folder, debug screenshots, `last_run.json` |

Everything except the `.py` / `.txt` / `requirements.txt` files is generated or contains secrets, and should not be committed.

---

## Troubleshooting

- **`invalid token` (403)**: `RUNNER_TOKEN` in the runner doesn't match the one in `Code.gs`.
- **`runner busy` (429)**: another job is still running. Wait for it to finish.
- **Google auth errors / `invalid_grant`**: delete `token.json` and restart. Sign in again when the browser opens.
- **Yupoo shows a lock or login page every time**: the profile is stale (older than `PROFILE_MAX_DAYS`). Run `/manual-login-rows` for those rows, or `/clear-profile` and log in again.
- **Image inserted but it's the wrong shot**: run `/clear-image-cache` (and `/clear-ai-classification-cache` if needed), then re‑run the row.
- **Image is on Drive but not in the Sheet**: Sheets rejected it. Use **Export Excel**.
- **`No module named openpyxl`**: `python -m pip install openpyxl`.
- **Playwright "Executable doesn't exist"**: `python -m playwright install chromium`.
