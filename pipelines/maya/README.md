# maya — company financials for madadim.net/maya

(Moved into the madadim repo from `MyPythonScripts/maya/` on 2026-12-01.)

Live at https://madadim.net/maya/ (first published 2026-11-30). Covers all ~476 TASE companies that file reports.
Per company: search, then revenue, profit, cash flow and balance-sheet charts over time, a debt section
(debt charts plus traded bond series), interested parties (בעלי עניין) and board/management.
**All sources are free**: no paid APIs and no PDF parsing.

## Sources (priority when they overlap: ixbrl > sec > maya)

| Layer | Source | Covers | History |
|---|---|---|---|
| 1 | ISA MAGNA iXBRL API: `xbrl.magna.isa.gov.il/api` ([spec PDF](https://xbrl.magna.isa.gov.il/he/assets/magna-xbrl-api.pdf)) | ~40 voluntary iXBRL filers (Bezeq, IAI, TASE, Electra, Hilan, Dimri, Doral…) | 2019→, quarterly |
| 2 | SEC EDGAR `companyfacts` | 32 dual-listed companies with a US ticker | many years |
| 3 | MAYA internal API: `maya.tase.co.il/api/v1/...` | every company | **snapshot only** (latest YTD, same period last year, last full year) |
| debt | TASE market API: `api.tase.co.il/api/company/securitydata` | every company with traded bonds / commercial paper (302 companies, ~970 series) | archived weekly |

MAYA also supplies company details, interested parties, board & management (the board list is empty
for dual-listed companies), and each company's securities list (which gives the bond series).

### History archives (committed, **never delete**)

- `data/snapshots/maya/<id>/<date>.json`: MAYA financial snapshots. MAYA gives no history, so this is how
  MAYA-only companies (e.g. Leumi, NewMed) build history, one quarter at a time. A new file is written only
  when the reported figures change. The market ratios (grid 4: P/B, P/E) move daily and are ignored.
- `data/snapshots/bonds/<id>/<date>.json`: each company's bond series (par outstanding, coupon, linkage, final
  redemption), written when anything changes. This gives a history of bond debt over time.

## Debt (added 2026-12-01)

- **From the financial statements** (`debt.py`). Metrics: bonds, loans and credit, financial debt (bonds + loans,
  excluding leases), cash, net debt (financial debt − cash) and lease liabilities. 53 companies have them.
  - **iXBRL:** these filers get the bonds/loans split. Each filing is composed from ~24 IFRS line items.
    - Filers mix totals and parts and sometimes tag the same amount twice. So totals use distinct values,
      and the secured/unsecured bank-loan breakdown is used only when no total-type tag exists.
    - Debt larger than the filing's own total liabilities is treated as mis-tagged and skipped.
    - Filings that stop tagging bonds lose their debt total: if the company has bonds on TASE and an earlier
      filing tagged bonds, a later filing without bonds gets no total (`run.drop_incomplete_debt`; Danya Cebus 2021).
  - **SEC:** these filers get totals only.
    - US-GAAP tags vary by filer, so `debt.gaap_series` picks one tag family per company (whatever its latest
      annual report uses) and applies it to all dates. Checked: Teva ~$16.8bn, Ormat $2.7bn, Nova $732M.
    - IFRS 20-F filers split bonds/loans unreliably (ICL), so their split is not shown.
  - MAYA has no debt line, so MAYA-only companies get no debt charts, only their traded bonds.
- **Traded bonds** (`src_bonds.py`).
  - Per series: par outstanding, market value, price, coupon, linkage, final redemption date.
  - Per company: total par, total market value, average coupon and average years to final redemption
    (both weighted by par), and a ladder of par by final-redemption year.
  - **Not available free:** credit ratings (Maalot/Midroog publish them on their own sites; not scraped),
    yield to maturity, duration, amortization schedules. Most Israeli bonds amortize, so the final date
    is later than most repayments.
  - Non-traded commercial paper (נע"מ ...-ל) has no market value or terms.

## Run

```
python discover.py         # rebuild universe.csv (~476 companies with a recent MAYA report, iXBRL flag,
                           # US tickers auto-matched to SEC; review ticker_source=auto). Run by hand now and then.
python run.py              # all companies: fetch everything, build data/site (~35 min incl. ~970 bond calls)
python run.py 281 604      # selected MAYA ids only
python run.py --offline    # rebuild from cached raw data in ~1 min (after code changes)
python publish.py          # copy data/site -> <repo>/maya; then commit+push
python weekly.py           # run + publish + commit/push (what the scheduled task does)
cd data/site && python -m http.server 8765   # preview at http://127.0.0.1:8765/?id=230
```

Setup: SEC requires a contact email in the User-Agent. Put `SEC_USER_AGENT=madadim-financials your@email`
in `maya/.env` (gitignored). Without it, SEC is skipped.

## Weekly job

Task Scheduler `\madadim\madadim maya refresh` runs Sundays 09:00 (set up 2026-12-01). It only runs while you are logged in,
and catches up if missed. The chain is `run_weekly.ps1` → `weekly.py`:

1. run.py for all companies;
2. publish.py (copies data/site into `maya/` at the repo root);
3. commit+push **only** `maya/`, `pipelines/maya/data/snapshots` and `pipelines/maya/source_conflicts.txt`.
   Other uncommitted work is left alone, but `git push` pushes any local commits too.

Register it with `register_tasks.ps1` at the repo root. Logs are kept 90 days in
`pipelines/maya/logs/maya_refresh_*.log`. Exit codes:
- 0 OK
- 1 more than half the MAYA fetches failed (nothing published)
- 2 git failed

The first test run (2026-12-01) exited 0.

## Files

| File | What it does |
|---|---|
| `universe.csv` | full company list from `discover.py` |
| `companies.csv` | manual overrides: a US ticker set here beats the auto-matched one |
| `discover.py` | builds universe.csv. Unmatched duals: Energean (London) and InPlay Oil (Toronto), not SEC filers |
| `src_maya.py` | MAYA details, snapshot (+ archive), interested parties, board |
| `src_ixbrl.py` | iXBRL search, batched 8 fields per request (larger requests get HTTP 403); filing-scale fixes; debt composition per filing |
| `src_sec.py` | SEC companyfacts → canonical facts + debt |
| `src_bonds.py` | TASE bond series, summary, par archive |
| `debt.py` | debt composition rules (IFRS parts, US-GAAP tag families) |
| `build.py` | `reconcile()` resolves conflicting filings/sources; merge by priority; periods (annual / quarterly / YTD, quarters derived from YTD differences); `cross_check()` |
| `run.py` | orchestrates all of the above; writes `data/site/` and `source_conflicts.txt` |
| `publish.py`, `weekly.py`, `run_weekly.ps1` | publishing and the scheduled job |
| `common.py` | paths, HTTP helper, metric catalogue (Hebrew/English labels) |
| `web/index.html` | static RTL page with plain SVG charts, copied to `data/site/` on each run |

Not committed (`.gitignore`): `.env`, `data/raw/` (re-fetchable API cache), `data/site/` (build output), logs.

## Data quality: automatic fixes and remaining conflicts

`build.reconcile()` corrects filer errors and logs them as FIXED in `source_conflicts.txt`. That file is
rewritten on every run (as of 2026-12-01: 30 fixes, 17 remaining conflicts). The rules:

- **Several iXBRL filings disagree on a period MAYA also has:** the value closest to MAYA wins. A losing
  filing more than 10% off MAYA scores a miss on that metric.
  - 2 misses on a metric: the filing is distrusted for that metric.
  - 2 misses on any one metric: the filing is "sloppy" and distrusted for every metric it got wrong even once.
- **A filing caught wrong once on a metric (or sloppy):** it gives way to MAYA wherever they are >10% apart.
  - If nothing confirms the value (no MAYA, no other filing), a sloppy filing's value is dropped.
- **Mis-scaled filings (×1000):** detected against comparatives in other filings (`src_ixbrl._filing_scale_fixes`,
  15% tolerance, because a filing can be both mis-scaled and restated).
- **Sign errors:** a value within 15% of MAYA's magnitude but of opposite sign takes MAYA's sign.

Cases seen and checked (2026-11-30 / 12-01, against the full iXBRL statements):

- **Fixed automatically:**
  - Bezeq 2026-01-100267: mis-scaled ×1000.
  - Electra 2025-01-045981 / 067166 / 096797 and 2026-01-052100: mis-scaled ×1000.
  - Malam-Team 2026-01-101239: tags shifted by one line (cost of sales as gross profit, gross profit as R&D;
    its 174M "operating profit" vs MAYA's 243M).
  - Doral 2026-01-106508: tags a *before-depreciation* subtotal as operating profit (8.0M − 103.7M D&A = the
    old −95.7M).
  - Bezeq 2026-01-073591: one-off typo (2025 pre-tax 2,691 vs 1,691).
  - SEC sign errors: Arbe and Odysight 2025 pre-tax, Purple Biotech 2025 EPS.
- **MAYA is wrong** (the chart already shows the filing):
  - Seah Medical 9M-2026 operating cash flow: the filing's 17.7M reconciles to the cash change; MAYA has 2.7M.
  - Dimri 9M-2025 operating cash flow: MAYA's −729.2M is a digit typo of −772.2M.
- **Legitimate CONFLICT lines** (the chart shows the higher-priority source):
  - Restatements: OPKO (divestiture); Arbe (MAYA has the preliminary 6-K, SEC the audited 20-F).
  - Definitions:
    - Priortech: holding company whose "revenue" includes its share of associates' profits; MAYA = sales only.
    - CION: MAYA = net investment income, SEC = GAAP net income.
    - IBI: revenue differs by ~2%.
    - Doral 2025 operating profit: the filing is before other gains/losses, MAYA after.
- **Debt quirks:**
  - Bezeq's "bonds" (7.8bn) probably include bank loans (TASE par 5.2bn).
  - Malam-Team's 2022–23 filings show ~3bn of bonds from an earlier, larger group structure (real, not a mis-tag).

## Other quirks

- The iXBRL CSV is Windows-1255 encoded.
- MAYA period parsing assumes a calendar fiscal year.
- Banks use a different MAYA field set (net interest income etc.); the page switches chart sets automatically.
- MAYA's Hebrew autocomplete is blocked from scripts; companies come from the financial-reports feed instead.
- MAYA's feed lists only companies with a report for the latest quarter. Late filers drop out of universe.csv
  until they report; their last published page is kept.
- MAYA/TASE APIs need a browser User-Agent; the TASE API also needs `Referer: https://market.tase.co.il/`.
