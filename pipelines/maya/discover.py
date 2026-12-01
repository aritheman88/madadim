"""Build universe.csv: every company with a recent periodic report on MAYA, plus
its corporate number, whether it files iXBRL to the ISA, and (for dual-listed
companies) its US ticker matched against SEC's company list.

    python discover.py

Company list source: MAYA's financial-reports feed (latest report per company,
~480 companies). Tickers in companies.csv you set by hand are never overwritten;
auto-matched tickers are marked ticker_source=auto so they can be reviewed.
"""
import csv
import re
import time

import requests

import src_ixbrl
import src_maya
import src_sec
from common import ROOT, http_json, load_env, read_json

FEED = "https://maya.tase.co.il/api/v1/reports/finance"
SUFFIXES = {"LTD", "LIMITED", "INC", "CORP", "CORPORATION", "CO", "COMPANY", "PLC", "NV", "N", "V",
            "SA", "AG", "LP", "THE", "HOLDINGS", "GROUP", "TECHNOLOGIES", "TECHNOLOGY"}


def feed_companies():
    out, page = {}, 1
    while True:
        r = requests.post(FEED, headers={**src_maya.HEADERS, "Content-Type": "application/json"},
                          json={"pageNumber": page}, timeout=60)
        r.raise_for_status()
        rows = r.json()
        if not rows:
            break
        for x in rows:
            if x.get("companyType") != "DELETED":
                out.setdefault(str(x["companyId"]), x)
        page += 1
        time.sleep(0.4)
    return out


def _norm(name):
    words = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper()).split()
    return " ".join(w for w in words if w not in SUFFIXES)


def sec_matcher():
    """name -> ticker using SEC's company_tickers.json (needs SEC_USER_AGENT)."""
    if not src_sec.user_agent():
        return None
    src_sec.ticker_to_cik("ICL")                       # downloads + caches the list
    data = read_json(ROOT / "data" / "raw" / "sec" / "company_tickers.json")
    by_name = {}
    for v in data.values():                           # file is ordered by market cap: keep first ticker
        by_name.setdefault(_norm(v["title"]), v["ticker"])
        by_name.setdefault(_norm(v["title"]).replace(" ", ""), v["ticker"])  # 'BIOLINE RX' vs 'BioLineRx'
    return lambda n: by_name.get(_norm(n)) or by_name.get(_norm(n).replace(" ", ""))


def main():
    load_env()
    manual = {}
    with open(ROOT / "companies.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("us_ticker"):
                manual[r["maya_id"]] = r["us_ticker"]

    feed = feed_companies()
    print(f"{len(feed)} companies in MAYA's financial-reports feed")
    ixbrl = src_ixbrl.covered_corporate_numbers()
    match = sec_matcher()
    if not match:
        print("SEC_USER_AGENT not set - dual-listed tickers will not be auto-matched")

    rows, failed = [], []
    for i, (mid, x) in enumerate(sorted(feed.items(), key=lambda kv: int(kv[0]))):
        try:
            d = src_maya._get(f"companies/{mid}/details") or {}
            time.sleep(0.4)
            name_en = ""
            if d.get("isDual"):                         # English name (needed to match SEC's list)
                en = http_json(f"{src_maya.BASE}/companies/{mid}/details",
                               headers={**src_maya.HEADERS, "Accept-Language": "en-US"}) or {}
                name_en = en.get("longName") or ""
                time.sleep(0.4)
        except RuntimeError as e:
            print(f"  ! {mid}: {e}")
            failed.append(mid)
            continue
        ticker, tsrc = manual.get(mid, ""), "manual" if mid in manual else ""
        if d.get("isDual"):
            if not ticker and match:
                ticker = match(name_en) or ""
                tsrc = "auto" if ticker else "not found"
        rows.append({
            "maya_id": mid, "name": d.get("name") or x.get("companyName"), "long_name": d.get("longName"),
            "long_name_en": name_en,
            "corporate_no": d.get("corporateNo"), "sub_branch": d.get("subBranch"),
            "is_dual": bool(d.get("isDual")), "in_ixbrl": d.get("corporateNo") in ixbrl,
            "us_ticker": ticker, "ticker_source": tsrc,
            "market_value": d.get("marketValue"),
        })
        if (i + 1) % 50 == 0:
            print(f"  {i + 1}/{len(feed)}")

    with open(ROOT / "universe.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    duals = [r for r in rows if r["is_dual"]]
    print(f"wrote universe.csv: {len(rows)} companies, {sum(r['in_ixbrl'] for r in rows)} file iXBRL, "
          f"{len(duals)} dual-listed ({sum(1 for r in duals if r['us_ticker'])} with a US ticker)")
    if failed:
        print(f"  {len(failed)} companies failed and are missing: {failed} - re-run to retry")
    for r in duals:
        print(f"  dual {r['maya_id']:>5} {r['long_name_en']!s:45} -> {r['us_ticker'] or '?'} ({r['ticker_source']})")


if __name__ == "__main__":
    main()
