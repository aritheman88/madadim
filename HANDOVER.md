# madadim.net: handover guide

Start here if you are taking over madadim.net. The README covers each data
source in detail; this page covers what you need to run the site.

## What it is

A static site served by **GitHub Pages** from the `main` branch of this repo
(public), at the custom domain **madadim.net** (`CNAME` file). There is no build
step: pages are plain HTML + JSON in the repo, and pushing to `main` publishes.
Most pages sit behind the shared `Lamas` password prompt (a soft gate in the page
JS, not real security: everything in this repo is public).

## Repos and systems involved

| What | Where | Notes |
|---|---|---|
| This site | `github.com/aritheman88/madadim` (public) | pages, JSON data, the refresh scripts |
| Trade map app | `github.com/aritheman88/Lobby99-trade` (separate repo) | React source + CBS import downloader for `/trade`. Check it out next to this repo as `trade/` or set `TRADE_APP_DIR`. Has its own `.env` |
| Lobby99 bots + lobbyist registry | `github.com/aritheman88/lobbybot` (private) | fills the RDS tables that `/lobbyists` and `/trade` read; also holds the `/lobbyists` export script |
| Database | AWS RDS Postgres, database `lobbybot` | lobbyist registry tables, `monthly_imports`, `hs_codes`, committee sessions |
| Domain | `madadim.net` DNS points at GitHub Pages | whoever holds the domain registration must keep it renewed |

To hand the site over, transfer the GitHub repos (Settings → Danger Zone →
Transfer ownership) to the new owner's account or a Lobby99 organization.
History, Pages and the custom domain move with the repo, and old URLs redirect.
Then the new owner re-checks Settings → Pages → custom domain.

## Pages and how each one is updated

| Page | Data | Updated by | Status |
|---|---|---|---|
| `/` CBS price indices | live CBS API + `*.json` from the fetchers | `refresh_all.py`, monthly | active |
| `/change/` | live CBS API | nothing to update | active |
| `/worldenergy/` | `worldenergy/energy_data.json` (Our World in Data) | `refresh_all.py`, monthly | active |
| `/lobbyists/` | `lobbyists/lobbyists_data.json` | `refresh_all.py` runs the lobbybot repo's `lobbyists/export_lobbyist_data.py` (reads RDS) | active |
| `/trade/` | `trade/data/*.json` | `trade_refresh.py`, weekly (needs the Lobby99-trade checkout + RDS) | active |
| `/maya/` | `maya/` | `pipelines/maya/` (MAYA, ISA iXBRL, SEC), weekly; see its README | active. **Never delete `pipelines/maya/data/snapshots/`**: it is the only history for MAYA-only companies. Optional `pipelines/maya/.env` with `SEC_USER_AGENT` |
| `/legislation/` | `legislation/legislation_data.json` | `refresh_all.py` runs `pipelines/legislation/build_db.py --refresh`; see its README. Needs the lobbybot checkout, PyMuPDF and, for scanned agendas, Tesseract with Hebrew | active. Look for `REVIEW` lines in the refresh log |
| `/gas/` | `gas/gas_data.json`, `gas/benchmarks.json` | `gas/gas_export.py` and `benchmark exports.py`, by hand | **frozen** (2026-12-01): source DB is not part of the handover; data stays as is |
| `/isi/` | `isi/*.json` | built from a local SQLite of Standards Institute protocols | **frozen** (2026-12-01) |

## Setting up a machine to run the refreshes

1. Clone this repo. For `/trade`, also clone `Lobby99-trade` next to it as `trade/`,
   or set the Windows environment variable `TRADE_APP_DIR` to its `israel-import-map` folder.
   For `/lobbyists`, also clone `lobbybot` next to it (or set `LOBBYBOT_DIR`): the export
   script lives there and uses lobbybot's `.env` for the RDS login.
2. Install Python 3.11+ and: `pip install requests openpyxl beautifulsoup4 psycopg2-binary python-dotenv pymupdf playwright`.
   (The trade app has its own `requirements.txt`.)
3. Copy `.env.example` to `.env` and fill in the API keys. (RDS credentials go in the
   lobbybot checkout's `.env`. For the export alone, a read-only login is enough.)
4. Test without touching git: `python refresh_all.py --no-git`.
5. Register the scheduled tasks (Windows):
   ```
   powershell -ExecutionPolicy Bypass -File register_tasks.ps1 -PythonExe C:\path\to\python.exe
   ```
   This creates `\madadim\madadim data refresh` (5th of each month, 06:00),
   `\madadim\madadim trade refresh` (Sundays 07:00) and `\madadim\madadim maya refresh`
   (Sundays 09:00). They run only while you are
   logged on, catch up a missed run, and log to `logs/`.

**Only one machine may run the scheduled tasks.** Each run commits and pushes to
`main`. `refresh_all.py` refuses to run if the working tree has uncommitted
changes, so keep that clone clean.

Task result codes: `refresh_all` 0 ok / 1 some fetchers failed / 2 git failed /
3 dirty tree. `trade_refresh` 0 ok / 1 download or export failed / 2 git failed.

## Things that break

- `fetch_cbs_avg_prices.py` needs an Israeli IP address.
- On Windows, `python` on PATH may be the Microsoft Store stub. Always pass a full
  interpreter path to `register_tasks.ps1`.
- If a page shows stale data, check `logs/` for the last run and the task's
  "Last Run Result" in Task Scheduler.
