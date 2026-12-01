"""MAYA (maya.tase.co.il) internal JSON API: company details, the 3-column
financial snapshot, interested parties, board & management.

The financial snapshot only ever shows: latest period (year-to-date),
same period last year, and last full year. History is built by archiving
every distinct snapshot under data/snapshots/maya/<id>/ — keep that folder.
"""
import datetime as dt
import hashlib
import json

from common import BROWSER_UA, METRICS, RAW, SNAP, http_json, read_json, write_json

BASE = "https://maya.tase.co.il/api/v1"
HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json",
           "Accept-Language": "he-IL", "Referer": "https://maya.tase.co.il/"}

# MAYA fieldCode -> canonical metric
FIELD_MAP = {
    "800": "total_assets", "830": "current_assets", "910": "equity",
    "950": "current_liabilities", "970": "noncurrent_liabilities",
    "600": "revenue", "620": "gross_profit", "635": "operating_profit",
    "660": "pretax_profit", "690": "net_profit", "691": "net_profit_parent",
    "696": "eps", "504": "dividend", "1430": "operating_cash_flow",
    # banks
    "1000": "total_assets", "1030": "credit_to_public", "1115": "public_deposits",
    "1150": "equity", "1220": "net_interest_income", "1221": "credit_loss_expense",
    "1240": "non_interest_income", "1250": "operating_expenses",
    "1260": "pretax_profit", "1290": "net_profit_parent", "1296": "eps",
}
CURRENCY = {"1": "ILS", "2": "USD"}
HE_MONTHS = {"ינואר": 1, "פברואר": 2, "מרץ": 3, "מרס": 3, "אפריל": 4, "מאי": 5, "יוני": 6,
             "יולי": 7, "אוגוסט": 8, "ספטמבר": 9, "אוקטובר": 10, "נובמבר": 11, "דצמבר": 12}


def _get(path):
    return http_json(f"{BASE}/{path}", headers=HEADERS)


def fetch_company(maya_id):
    """Fetch all MAYA endpoints for one company; cache raw JSON; archive the financial snapshot."""
    out = {
        "details": _get(f"companies/{maya_id}/details"),
        "financials": _get(f"companies/{maya_id}/financials"),
        "interested_parties": _get(f"interested-parties/by_company?companyId={maya_id}"),
        "board": _get(f"board-and-management/by_company?companyId={maya_id}"),  # None for dual-listed
    }
    write_json(RAW / "maya" / f"{maya_id}.json", out)
    if out["financials"] and out["financials"].get("financials"):
        archive_snapshot(maya_id, out["financials"])
    return out


def _digest(fin):
    """Hash of the reported figures only. Grid 4 holds market ratios (P/B, P/E), which move with
    the share price every day; including them would archive a new snapshot every run."""
    core = dict(fin, financials=[f for f in fin.get("financials") or [] if str(f.get("gridNumber")) != "4"])
    return hashlib.sha1(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def archive_snapshot(maya_id, fin):
    """Save the snapshot only if it differs from the newest archived one."""
    folder = SNAP / "maya" / str(maya_id)
    digest = _digest(fin)
    existing = sorted(folder.glob("*.json")) if folder.exists() else []
    if existing and _digest(read_json(existing[-1])["financials"]) == digest:
        return False
    write_json(folder / f"{dt.date.today().isoformat()}.json",
               {"fetched": dt.date.today().isoformat(), "sha1": digest, "financials": fin})
    return True


def _month_end(y, m):
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - dt.timedelta(days=1)).isoformat()


def _parse_headline(text):
    """'ספטמבר 2026' -> (2026, 9); 'שנתי 2025' -> (2025, 12)."""
    parts = text.split()
    year = int(parts[-1])
    month = 12 if parts[0] == "שנתי" else HE_MONTHS[parts[0]]
    return year, month


def _num(s):
    if s is None:
        return None
    s = str(s).replace(",", "").replace("%", "").strip()
    if s in ("", "---", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def snapshot_facts(fin, ref):
    """Turn one MAYA snapshot into canonical facts.
    Assumes a calendar fiscal year (true for nearly all TASE companies)."""
    h = fin["headline"]
    unit = CURRENCY.get(str(h.get("currencyCode")), str(h.get("currencyName")))
    scale = 1000 if "אלפי" in (h.get("currencyName") or "") else 1
    cols = {"valueCurrPeriod": _parse_headline(h["currPeriodHeadLine"]),
            "valuePrevPeriod": _parse_headline(h["prevPeriodHeadLine"]),
            "valuePrevYear": _parse_headline(h["prevYearHeadLine"])}
    facts = []
    for row in fin["financials"]:
        metric = FIELD_MAP.get(str(row["fieldCode"]))
        if not metric:
            continue
        kind = METRICS[metric]["kind"]
        for col, (y, m) in cols.items():
            v = _num(row.get(col))
            if v is None:
                continue
            facts.append({
                "metric": metric,
                "start": None if kind == "stock" else f"{y}-01-01",
                "end": _month_end(y, m),
                "value": v if kind == "per_share" else v * scale,
                "unit": unit,
                "source": "maya",
                "ref": ref,
            })
    return facts


def all_facts(maya_id):
    """Facts from every archived snapshot of this company (newer snapshots listed last)."""
    folder = SNAP / "maya" / str(maya_id)
    facts = []
    for p in sorted(folder.glob("*.json")) if folder.exists() else []:
        snap = read_json(p)
        facts += snapshot_facts(snap["financials"], f"snapshot {snap['fetched']}")
    return facts


def people(raw):
    """Slim interested-parties and board lists for the site."""
    ip = (raw.get("interested_parties") or {}).get("interestedParties") or []
    parties = [{
        "name": (p.get("interestedPartyName") or "").strip(),
        "security": p.get("securityName"),
        "capital_pct": p.get("capital"),
        "voting_pct": p.get("voting"),
        "market_cap_m": p.get("marketCap"),
        "as_of": (p.get("balanceDate") or "")[:10],
    } for p in ip]
    board_raw = (raw.get("board") or {}).get("boardAndManagements") or []
    board = [{
        "name": " ".join((b.get("fullName") or "").split()),
        "positions": [x.get("positionName") for x in b.get("positions") or []],
        "financial_expert": b.get("financialExpert"),
        "audit_committee": b.get("inspectionCommittee"),
        "holdings": [{"security": x.get("securityName"), "balance": x.get("balance"),
                      "capital_pct": x.get("capital"), "as_of": (x.get("balanceDate") or "")[:10]}
                     for x in b.get("holdings") or []],
    } for b in board_raw]
    return {"interested_parties": parties, "board": board,
            "board_as_of": (raw.get("board") or {}).get("validityDate"),
            "parties_as_of": (raw.get("interested_parties") or {}).get("securitiesValidityDate")}
