"""Traded bonds and commercial paper of each company (TASE). Free, no key.

- The list of a company's securities comes with the MAYA details we already fetch ("secrities").
- Per-series terms come from the TASE market site's API:
  api.tase.co.il/api/company/securitydata?securityId=<id>&lang=0
  -> coupon (AnnualInterest), linkage, final redemption date, price, market value, par outstanding.
- Not available here: credit rating, yield to maturity, duration, amortization schedule.

Par outstanding is archived under data/snapshots/bonds/<maya_id>/ whenever it changes, so
bond debt builds a history over time (like the MAYA financial snapshots). Never delete it.
"""
import datetime as dt
import hashlib
import json
import time

from common import BROWSER_UA, RAW, SNAP, http_json, read_json, write_json

API = "https://api.tase.co.il/api/company/securitydata"
HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json", "Referer": "https://market.tase.co.il/"}
BOND_TYPES = {
    'אג"ח קונצרני': "אג\"ח",
    'אג"ח להמרה': "אג\"ח להמרה",
    'ני"ע מסחריים': "נייר ערך מסחרי",
    'אג"ח מובנות': "אג\"ח מובנית",
    "אגח הוני ניתן למחיקה": "אג\"ח הוני (ניתן למחיקה)",
    "אגח הוני ניתן להמרה": "אג\"ח הוני (ניתן להמרה)",
    "אגח משלם במניות": "אג\"ח משלם במניות",
}


def series_of(raw_maya):
    """Bond-type securities listed for a company in its MAYA details."""
    secs = ((raw_maya or {}).get("details") or {}).get("secrities") or []
    return [s for s in secs if s.get("securityType") in BOND_TYPES and not s.get("isDeleted")]


def fetch_series(security_id, offline=False):
    path = RAW / "tase" / f"{security_id}.json"
    if offline:
        return read_json(path)
    data = http_json(API, headers=HEADERS, params={"securityId": security_id, "lang": 0})
    write_json(path, data)
    return data


def _date(s):
    try:
        return dt.datetime.strptime(s, "%d/%m/%Y").date().isoformat()
    except (TypeError, ValueError):
        return None


def _float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def company_bonds(maya_id, raw_maya, offline=False, pause=0.3):
    """Fetch terms for each series, archive par outstanding, return the site payload (or None)."""
    rows = []
    for s in series_of(raw_maya):
        sid = s["securityId"]
        try:
            t = fetch_series(sid, offline) or {}
        except Exception as e:                     # keep the MAYA-level fields if TASE fails
            print(f"  [bonds] {sid} FAILED: {e}")
            t = read_json(RAW / "tase" / f"{sid}.json", {}) or {}
        if not offline:
            time.sleep(pause)
        par = s.get("issuedPaidUp") or t.get("RegisteredCapital")
        mv = t.get("MarketValue")                  # thousands of NIS
        if not mv and not s.get("marketCap"):      # non-traded commercial paper (נע"מ ...-ל): no market value
            mv, s = None, dict(s, marketCap=None)
        rows.append({
            "id": sid, "isin": s.get("isin"), "symbol": s.get("symbol"),
            "name": " ".join((s.get("securityName") or "").split()),
            "type": BOND_TYPES[s["securityType"]],
            "par": par,
            "market_value_m": mv / 1000 if mv is not None else s.get("marketCap"),
            "price": _float(t.get("LastRate") or t.get("BaseRate")),
            "coupon": _float(t.get("AnnualInterest")),
            "linkage": t.get("Linkage"),
            "redemption": _date(t.get("RedemptionDate")),
            "price_date": _date(t.get("EODTradeDate")),
        })
    if not rows:
        return None
    rows.sort(key=lambda r: (r["redemption"] or "9999", r["name"]))
    history = _archive(maya_id, rows)
    return {"series": rows, "summary": summarize(rows), "history": history}


def summarize(rows):
    par = [r for r in rows if r["par"]]
    total = sum(r["par"] for r in par)
    today = dt.date.today()

    def wavg(key):
        xs = [(r[key], r["par"]) for r in par if r[key] is not None]
        w = sum(p for _, p in xs)
        return sum(v * p for v, p in xs) / w if w else None

    for r in par:
        r["_years"] = ((dt.date.fromisoformat(r["redemption"]) - today).days / 365.25) if r["redemption"] else None
    ladder = {}
    for r in par:
        if r["redemption"]:
            y = r["redemption"][:4]
            ladder[y] = ladder.get(y, 0) + r["par"]
    out = {
        "count": len(rows), "total_par": total,
        "total_market_value_m": sum(r["market_value_m"] or 0 for r in rows),
        "avg_coupon": wavg("coupon"), "avg_years_to_final": wavg("_years"),
        "final_redemption_by_year": dict(sorted(ladder.items())),
    }
    for r in par:
        r.pop("_years", None)
    return out


def _archive(maya_id, rows):
    """Archive par outstanding when it changes; return [(date, total_par)] history."""
    folder = SNAP / "bonds" / str(maya_id)
    core = [{k: r[k] for k in ("id", "name", "type", "par", "coupon", "linkage", "redemption")} for r in rows]
    digest = hashlib.sha1(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    existing = sorted(folder.glob("*.json")) if folder.exists() else []
    if not existing or read_json(existing[-1]).get("sha1") != digest:
        write_json(folder / f"{dt.date.today().isoformat()}.json",
                   {"fetched": dt.date.today().isoformat(), "sha1": digest, "series": core})
        existing = sorted(folder.glob("*.json"))
    hist = []
    for p in existing:
        snap = read_json(p)
        hist.append({"date": snap["fetched"], "total_par": sum(s["par"] or 0 for s in snap["series"])})
    return hist
