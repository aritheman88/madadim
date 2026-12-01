"""ISA MAGNA data-exploration API (iXBRL filings). Free, no key.
Spec: https://xbrl.magna.isa.gov.il/he/assets/magna-xbrl-api.pdf

Only companies that voluntarily file iXBRL are covered (~45 as of 2026-11).
"""
import csv
import datetime as dt
import io
import time

import requests

import debt
from common import BROWSER_UA, RAW, http_json, read_json, write_json

API = "https://xbrl.magna.isa.gov.il/api"
PUBLIC = "https://xbrl.magna.isa.gov.il/public/search"
HEADERS = {"User-Agent": BROWSER_UA, "Accept": "application/json"}

# canonical metric -> IFRS tags in priority order (first one present wins per period)
TAGS = {
    "revenue": ["ifrs-full:Revenue", "ifrs-full:RevenueFromContractsWithCustomers"],
    "gross_profit": ["ifrs-full:GrossProfit"],
    "operating_profit": ["ifrs-full:ProfitLossFromOperatingActivities"],
    "pretax_profit": ["ifrs-full:ProfitLossBeforeTax"],
    "net_profit": ["ifrs-full:ProfitLoss"],
    "net_profit_parent": ["ifrs-full:ProfitLossAttributableToOwnersOfParent"],
    "eps": ["ifrs-full:BasicEarningsLossPerShare"],
    "operating_cash_flow": ["ifrs-full:CashFlowsFromUsedInOperatingActivities"],
    "total_assets": ["ifrs-full:Assets"],
    "current_assets": ["ifrs-full:CurrentAssets"],
    "equity": ["ifrs-full:Equity"],
    "current_liabilities": ["ifrs-full:CurrentLiabilities"],
    "noncurrent_liabilities": ["ifrs-full:NoncurrentLiabilities"],
}
# debt line items: fetched as "_d:<part>" pseudo-metrics, composed per filing by debt.compose_ifrs
DEBT_TAGS = {f"_d:{k}": [f"ifrs-full:{t}"] for k, t in debt.IFRS_PARTS.items()}
ALL_TAGS = {**TAGS, **DEBT_TAGS}
BATCH = 8          # the API's firewall rejects requests with many fields (HTTP 403)


def init(refresh=False):
    """Company list + tag list (changes rarely; cached)."""
    path = RAW / "ixbrl" / "init.json"
    data = read_json(path)
    if data is None or refresh:
        data = http_json(f"{API}/init", headers=HEADERS)  # follows 302 to /public/search/init.json
        write_json(path, data)
    return data


def covered_corporate_numbers():
    return {e["_id"] for e in init()["entities"]}


def search(corporate_nos, from_year=2015, to_year=None, timeout_s=300):
    """Search the given companies for all tags, in batches of fields. Returns CSV rows (dicts)."""
    to_year = to_year or dt.date.today().year
    ents = {e["_id"]: e for e in init()["entities"]}
    entities = [{"_id": c, "name": ents[c]["name"], "branch_id": ents[c]["branch_id"]}
                for c in corporate_nos if c in ents]
    if not entities:
        return []
    tags = [t for ts in ALL_TAGS.values() for t in ts]
    header, lines = None, []
    for i in range(0, len(tags), BATCH):
        body = {"branches": [], "entities": entities,
                "xbrlFields": [{"name": t, "label": t.split(":")[1]} for t in tags[i:i + BATCH]],
                "fromYear": from_year, "toYear": to_year, "quarters": []}
        res = http_json(f"{API}/search", method="POST", headers=HEADERS, body=body)
        t0 = time.time()
        while res.get("status") in ("pending", "still pending"):
            if time.time() - t0 > timeout_s:
                raise TimeoutError("iXBRL search still pending")
            time.sleep(2)
            res = http_json(f"{API}/search", method="POST", headers=HEADERS, body={"guid": res["guid"]})
        if res.get("status") not in ("report-generated", "download"):
            raise RuntimeError(f"iXBRL search failed: {res}")
        if not res.get("count"):
            continue
        r = requests.get(f"{PUBLIC}/{res['file']}.csv", headers=HEADERS, timeout=300)
        r.raise_for_status()
        part = r.content.decode("cp1255", errors="replace").splitlines()   # Windows-1255, not UTF-8
        header = header or part[0]
        lines += part[1:]
        time.sleep(1)
    if header is None:
        return []
    text = "\n".join([header] + lines)
    (RAW / "ixbrl").mkdir(parents=True, exist_ok=True)
    (RAW / "ixbrl" / "last_search.csv").write_text(text, encoding="utf-8")
    return list(csv.DictReader(io.StringIO(text)))


def _iso(d):
    return dt.datetime.strptime(d.strip(), "%d/%m/%Y").date().isoformat()


def _filing_scale_fixes(parsed):
    """Some filings are tagged with a scale but carry unscaled values (seen: Bezeq Q3-2026,
    every number 1000x too small). Every filing repeats prior-period comparatives, so compare
    each filing's values with other filings' values for the same (tag, period); if they are
    consistently off by 10^3 or 10^6, return that correction factor for the filing."""
    by_key = {}
    for p in parsed:
        by_key.setdefault(p["key"], {})[p["ref"]] = p["value"]
    ratios = {}
    for vals in by_key.values():
        for ref, v in vals.items():
            for ref2, v2 in vals.items():
                if ref2 != ref and v and v2:
                    ratios.setdefault(ref, []).append(v2 / v)
    fixes = {}
    for ref, rs in ratios.items():
        rs.sort()
        med = rs[len(rs) // 2]
        for f in (1e3, 1e6):
            # 15%, not 2%: a filing can be both mis-scaled AND restated (Electra 2025-01-045981)
            if abs(med / f - 1) < 0.15:
                fixes[ref] = f
    return fixes


def cached_rows():
    """Rows of the last search (for offline rebuilds)."""
    p = RAW / "ixbrl" / "last_search.csv"
    return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8")))) if p.exists() else []


def facts_from_rows(rows):
    """CSV rows -> {corporate_no: [facts]}. Keeps only undimensioned (consolidated total) facts.
    Returns one fact per (metric, period, filing): the same period usually appears in several
    filings, and build.reconcile() decides between them (filers sometimes mis-tag one filing)."""
    tag_to_metric = {t: (m, i) for m, tags in ALL_TAGS.items() for i, t in enumerate(tags)}
    parsed = []
    for r in rows:
        if r.get("Axis") or r.get("Member") or r.get("ExplicitMember") or r.get("TypedMember"):
            continue
        hit = tag_to_metric.get(r["Tag"])
        if not hit:
            continue
        metric, prio = hit
        try:
            value = float(r["Fact"])
        except (TypeError, ValueError):
            continue
        period = r["Period"]
        if " - " in period:
            start, end = (_iso(x) for x in period.split(" - "))
        else:
            start, end = None, _iso(period)
        parsed.append({"corp": r["Company ID"], "metric": metric, "prio": prio, "start": start, "end": end,
                       "value": value, "measure": r["Measure"], "ref": r["Reference Number"],
                       "key": (r["Company ID"], r["Tag"], start, end)})
    fixes = _filing_scale_fixes([p for p in parsed if p["metric"] != "eps"])
    for ref, f in fixes.items():
        print(f"  [ixbrl] filing {ref}: values off by x{f:g} vs other filings - rescaled")
    best = {}
    for p in parsed:
        metric = p["metric"]
        value = p["value"] * (fixes.get(p["ref"], 1) if metric != "eps" else 1)
        key = (p["corp"], metric, p["start"], p["end"], p["ref"])
        cand = (p["prio"], _neg(p["ref"]), {
            "metric": metric, "start": p["start"], "end": p["end"], "value": value,
            "unit": p["measure"].split("/")[0] if metric == "eps" else p["measure"],
            "source": "ixbrl", "ref": p["ref"],
        })
        if key not in best or cand[:2] < best[key][:2]:
            best[key] = cand
    out, parts = {}, {}
    for (corp, *_), (_, _, fact) in best.items():
        if fact["metric"].startswith("_d:"):
            k = (corp, fact["end"], fact["ref"], fact["unit"])
            parts.setdefault(k, {})[fact["metric"][3:]] = fact["value"]
        else:
            out.setdefault(corp, []).append(fact)
    liab = {}                                      # (corp, end, ref) -> total liabilities, for a sanity check
    for corp, fs in out.items():
        for f in fs:
            if f["metric"] in ("current_liabilities", "noncurrent_liabilities"):
                liab[(corp, f["end"], f["ref"])] = liab.get((corp, f["end"], f["ref"]), 0) + f["value"]
    for (corp, end, ref, unit), p in parts.items():
        composed = debt.compose_ifrs(p)
        total = liab.get((corp, end, ref))
        if total and max(composed.get("financial_debt", 0), composed.get("bonds", 0), composed.get("loans", 0)) > total:
            print(f"  [ixbrl] {corp} {ref} {end}: debt exceeds total liabilities - mis-tagged, skipped")
            composed = {k: v for k, v in composed.items() if k in ("cash",)}
        for metric, value in composed.items():
            out.setdefault(corp, []).append({"metric": metric, "start": None, "end": end, "value": value,
                                             "unit": unit, "source": "ixbrl", "ref": ref})
    return out


def _neg(ref):
    """Sort key so later filing references ('2025-01-123456') sort first."""
    return tuple(-int(x) if x.isdigit() else x for x in ref.split("-"))
