"""SEC EDGAR XBRL 'companyfacts' API for dual-listed companies. Free, no key,
but SEC requires a User-Agent with a contact email: set SEC_USER_AGENT in maya/.env
(e.g.  SEC_USER_AGENT=madadim-financials you@example.com).
SEC fair-access limit is 10 requests/second; we make a handful per run."""
import os

import debt
from common import RAW, http_json, read_json, write_json

TAGS = {
    "revenue": [("us-gaap", "Revenues"), ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
                ("us-gaap", "SalesRevenueNet"), ("ifrs-full", "Revenue"),
                ("ifrs-full", "RevenueFromContractsWithCustomers")],
    "gross_profit": [("us-gaap", "GrossProfit"), ("ifrs-full", "GrossProfit")],
    "operating_profit": [("us-gaap", "OperatingIncomeLoss"), ("ifrs-full", "ProfitLossFromOperatingActivities")],
    "pretax_profit": [("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
                      ("us-gaap", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
                      ("ifrs-full", "ProfitLossBeforeTax")],
    "net_profit": [("us-gaap", "ProfitLoss"), ("ifrs-full", "ProfitLoss")],
    "net_profit_parent": [("us-gaap", "NetIncomeLoss"), ("ifrs-full", "ProfitLossAttributableToOwnersOfParent")],
    "eps": [("us-gaap", "EarningsPerShareBasic"), ("ifrs-full", "BasicEarningsLossPerShare")],
    "operating_cash_flow": [("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
                            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities")],
    "total_assets": [("us-gaap", "Assets"), ("ifrs-full", "Assets")],
    "current_assets": [("us-gaap", "AssetsCurrent"), ("ifrs-full", "CurrentAssets")],
    "equity": [("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
               ("us-gaap", "StockholdersEquity"), ("ifrs-full", "Equity")],
    "current_liabilities": [("us-gaap", "LiabilitiesCurrent"), ("ifrs-full", "CurrentLiabilities")],
    "noncurrent_liabilities": [("us-gaap", "LiabilitiesNoncurrent"), ("ifrs-full", "NoncurrentLiabilities")],
}
FORMS = {"10-K", "10-Q", "20-F", "40-F", "6-K", "10-K/A", "20-F/A", "10-Q/A"}


def user_agent():
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    return ua if "@" in ua else None


def _headers():
    return {"User-Agent": user_agent(), "Accept": "application/json"}


def ticker_to_cik(ticker):
    path = RAW / "sec" / "company_tickers.json"
    data = read_json(path)
    if data is None:
        data = http_json("https://www.sec.gov/files/company_tickers.json", headers=_headers())
        write_json(path, data)
    for v in data.values():
        if v["ticker"].upper() == ticker.upper():
            return int(v["cik_str"])
    return None


def facts(ticker, offline=False):
    """Canonical facts for a US-listed ticker, or [] if SEC_USER_AGENT is not set.
    offline=True parses the cached companyfacts file instead of fetching."""
    if offline:
        data = read_json(RAW / "sec" / f"{ticker}.json")
        if data is None:
            return []
    else:
        if not user_agent():
            print(f"  [sec] SEC_USER_AGENT not set in maya/.env - skipping {ticker}")
            return []
        cik = ticker_to_cik(ticker)
        if not cik:
            print(f"  [sec] ticker {ticker} not found")
            return []
        data = http_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", headers=_headers())
        write_json(RAW / "sec" / f"{ticker}.json", data)
    out = []
    for metric, tags in TAGS.items():
        best = {}
        for prio, (tax, tag) in enumerate(tags):
            units = data.get("facts", {}).get(tax, {}).get(tag, {}).get("units", {})
            for unit, items in units.items():
                for it in items:
                    if it.get("form") not in FORMS:
                        continue
                    key = (it.get("start"), it["end"])
                    cand = (prio, _neg_date(it.get("filed", "")), {
                        "metric": metric, "start": it.get("start"), "end": it["end"],
                        "value": float(it["val"]), "unit": unit.split("/")[0],
                        "source": "sec", "ref": f"{it.get('form')} {it.get('accn')}",
                    })
                    if key not in best or cand[:2] < best[key][:2]:
                        best[key] = cand
        out += [c[2] for c in best.values()]
    return out + debt_facts(data)


def debt_facts(data):
    """Debt metrics composed from balance-sheet parts (see debt.py), one set per balance date."""
    out = []
    for tax, partmap in (("us-gaap", debt.GAAP_PARTS), ("ifrs-full", debt.IFRS_PARTS)):
        latest, annual_ends = {}, set()        # (end, unit) -> {part: (filed, value, ref)}
        for part, tag in partmap.items():
            units = data.get("facts", {}).get(tax, {}).get(tag, {}).get("units", {})
            for unit, items in units.items():
                for it in items:
                    if it.get("form") not in FORMS or it.get("start"):
                        continue
                    if it.get("form", "").rstrip("/A") in ("10-K", "20-F", "40-F") and it.get("fp") == "FY":
                        annual_ends.add(it["end"])
                    k = (it["end"], unit)
                    prev = latest.setdefault(k, {}).get(part)
                    if prev is None or it.get("filed", "") > prev[0]:
                        latest[k][part] = (it.get("filed", ""), float(it["val"]), f"{it.get('form')} {it.get('accn')}")
        if not latest:
            continue
        for unit in {u for _, u in latest}:
            by_end = {e: {k: v[1] for k, v in parts.items()} for (e, u), parts in latest.items() if u == unit}
            refs = {e: max(parts.values())[2] for (e, u), parts in latest.items() if u == unit}
            if tax == "us-gaap":
                fy = max((e for e in by_end if e in annual_ends), default=max(by_end))
                composed = debt.gaap_series(by_end, fy)
            else:
                composed = {e: debt.compose_ifrs(p) for e, p in by_end.items()}
            for end, ms in composed.items():
                for metric, value in ms.items():
                    if metric in ("bonds", "loans"):   # IFRS 20-F filers split these unreliably (ICL)
                        continue
                    out.append({"metric": metric, "start": None, "end": end, "value": value,
                                "unit": unit, "source": "sec", "ref": refs[end]})
    return out


def _neg_date(s):
    return tuple(-int(x) for x in s.split("-")) if s else (0,)
