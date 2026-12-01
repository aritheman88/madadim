"""Shared paths, HTTP helpers and the canonical metric catalogue."""
import json
import os
import pathlib
import time

import requests

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data"
RAW = DATA / "raw"              # cached API responses (re-fetchable)
SNAP = DATA / "snapshots"       # MAYA financial snapshots — the only history for MAYA-only companies; never delete
SITE = DATA / "site"            # JSON the web page reads

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")


def load_env():
    """Read maya/.env (KEY=VALUE lines) into os.environ without overriding existing vars."""
    p = ROOT / ".env"
    if not p.exists():
        return
    raw = p.read_bytes()
    # PowerShell 5.1 '>' writes UTF-16 with a BOM; Notepad may add a UTF-8 BOM
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))


def http_json(url, *, method="GET", headers=None, params=None, body=None, retries=3, pause=1.0):
    """Fetch JSON with retries. Returns None on HTTP 204 (no content)."""
    last = None
    for attempt in range(retries):
        try:
            r = requests.request(method, url, headers=headers, params=params, json=body, timeout=60)
            if r.status_code == 204:
                return None
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}: {r.text[:200]}"
            if r.status_code in (400, 401, 403, 404):
                break
        except (requests.RequestException, ValueError) as e:
            last = repr(e)
        time.sleep(pause * (attempt + 1) * 2)
    raise RuntimeError(f"{method} {url} failed: {last}")


def write_json(path, obj):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def read_json(path, default=None):
    path = pathlib.Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Canonical metrics. kind: "flow" = income/cash-flow item over a period,
# "stock" = balance-sheet item at a date, "per_share" = EPS (not scaled).
# Each source maps its own identifiers onto these keys.
# ---------------------------------------------------------------------------
METRICS = {
    "revenue":            {"he": "הכנסות",                    "en": "Revenue",                  "kind": "flow"},
    "gross_profit":       {"he": "רווח גולמי",                "en": "Gross profit",             "kind": "flow"},
    "operating_profit":   {"he": "רווח תפעולי",               "en": "Operating profit",         "kind": "flow"},
    "pretax_profit":      {"he": "רווח לפני מס",              "en": "Profit before tax",        "kind": "flow"},
    "net_profit":         {"he": "רווח נקי",                  "en": "Net profit",               "kind": "flow"},
    "net_profit_parent":  {"he": "רווח נקי לבעלי המניות",     "en": "Net profit to owners",     "kind": "flow"},
    "eps":                {"he": "רווח למניה (בסיסי)",        "en": "Basic EPS",                "kind": "per_share"},
    "operating_cash_flow": {"he": "תזרים מפעילות שוטפת",      "en": "Operating cash flow",      "kind": "flow"},
    "dividend":           {"he": "דיבידנד ששולם",             "en": "Dividends paid",           "kind": "flow"},
    "total_assets":       {"he": "סך מאזן",                   "en": "Total assets",             "kind": "stock"},
    "current_assets":     {"he": "נכסים שוטפים",              "en": "Current assets",           "kind": "stock"},
    "equity":             {"he": "הון עצמי",                  "en": "Equity",                   "kind": "stock"},
    "current_liabilities": {"he": "התחייבויות שוטפות",        "en": "Current liabilities",      "kind": "stock"},
    "noncurrent_liabilities": {"he": "התחייבויות לא שוטפות",  "en": "Non-current liabilities",  "kind": "stock"},
    # debt (composed from balance-sheet parts, see debt.py; iXBRL and SEC only)
    "financial_debt":     {"he": "חוב פיננסי (ללא חכירות)",   "en": "Financial debt (excl. leases)", "kind": "stock"},
    "bonds":              {"he": "אגרות חוב",                 "en": "Bonds",                    "kind": "stock"},
    "loans":              {"he": "הלוואות ואשראי",            "en": "Loans and credit",         "kind": "stock"},
    "net_debt":           {"he": "חוב פיננסי נטו",            "en": "Net financial debt",       "kind": "stock"},
    "cash":               {"he": "מזומנים ושווי מזומנים",     "en": "Cash and equivalents",     "kind": "stock"},
    "lease_liabilities":  {"he": "התחייבויות חכירה",          "en": "Lease liabilities",        "kind": "stock"},
    # banks (Bank of Israel reporting format)
    "net_interest_income": {"he": "הכנסות ריבית, נטו",        "en": "Net interest income",      "kind": "flow"},
    "non_interest_income": {"he": "הכנסות שאינן מריבית",      "en": "Non-interest income",      "kind": "flow"},
    "credit_loss_expense": {"he": "הוצאות בגין הפסדי אשראי",  "en": "Credit loss expense",      "kind": "flow"},
    "operating_expenses": {"he": "הוצאות תפעוליות ואחרות",    "en": "Operating & other expenses", "kind": "flow"},
    "credit_to_public":   {"he": "אשראי לציבור",              "en": "Credit to the public",     "kind": "stock"},
    "public_deposits":    {"he": "פקדונות הציבור",            "en": "Deposits from the public", "kind": "stock"},
}
