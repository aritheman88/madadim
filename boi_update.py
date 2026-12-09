"""
boi_update.py
=============
Downloads monthly series from the Bank of Israel SDMX API
(edge.boi.org.il) and writes boi_rates.json for use by index.html:
  EXR          USD/NIS and EUR/NIS exchange rates
  BR           Bank of Israel policy interest rate (daily -> monthly mean)
  ZCM          inflation expectations and zero-coupon government yields
  BIR_MRTG_99  interest rates on newly issued housing loans (mortgages)

Run any time you want fresh data:
    python boi_update.py

Requirements:
    pip install requests
"""

import argparse
import json
import os
import sys
from datetime import datetime

import requests

BOI_BASE = "https://edge.boi.org.il/FusionEdgeServer/sdmx/v2/data/dataflow/BOI.STATISTICS"

FX    = {"flow": "EXR",         "category": "Exchange Rates",          "unit": "₪", "rate": False}
RATE  = {"flow": "BR",          "category": "Interest Rates",          "unit": "%", "rate": True}
ZCM   = {"flow": "ZCM",         "category": "Bond Yields & Inflation Expectations", "unit": "%", "rate": True}
MRTG  = {"flow": "BIR_MRTG_99", "category": "Mortgages",               "unit": "%", "rate": True}

# Mortgage series are "Total banking system", newly issued housing loans.
# "rate": True means the value is itself a percentage: it may be zero or
# negative (real yields, inflation expectations), and a year-on-year % change
# of it is meaningless, so pct_year is left null.
SERIES = [
    {**FX,   "code": "BOI_USD_ILS", "name": "USD / NIS", "series_id": "RER_USD_ILS"},
    {**FX,   "code": "BOI_EUR_ILS", "name": "EUR / NIS", "series_id": "RER_EUR_ILS"},
    {**RATE, "code": "BOI_RATE", "name": "Bank of Israel interest rate (monthly avg.)", "series_id": "MNT_RIB_BOI_D"},
    {**ZCM,  "code": "BOI_INFEXP_1Y",  "name": "Inflation expectations, 1 yr (capital market)",  "series_id": "EXP_EXP_01Y_BI_MA"},
    {**ZCM,  "code": "BOI_INFEXP_5Y",  "name": "Inflation expectations, 5 yr (capital market)",  "series_id": "EXP_EXB_ZD_5Y_MA"},
    {**ZCM,  "code": "BOI_INFEXP_10Y", "name": "Inflation expectations, 10 yr (capital market)", "series_id": "EXP_EXB_ZD_10Y_MA"},
    {**ZCM,  "code": "BOI_INFEXP_FCST_1Y", "name": "Inflation expectations, 1 yr (forecasters avg.)", "series_id": "EXP_HAZ_MAD_AVG_01Y_MA"},
    {**ZCM,  "code": "BOI_YLD_NOM_1Y",  "name": "Gov. bond yield, nominal 1 yr (zero coupon)",  "series_id": "ZC_TSB_ZND_01Y_MA"},
    {**ZCM,  "code": "BOI_YLD_NOM_5Y",  "name": "Gov. bond yield, nominal 5 yr (zero coupon)",  "series_id": "ZC_TSB_ZND_05Y_MA"},
    {**ZCM,  "code": "BOI_YLD_NOM_10Y", "name": "Gov. bond yield, nominal 10 yr (zero coupon)", "series_id": "ZC_TSB_ZND_10Y_MA"},
    {**ZCM,  "code": "BOI_YLD_REAL_5Y",  "name": "Gov. bond yield, real 5 yr (zero coupon)",  "series_id": "ZC_TSB_ZRD_05Y_MA"},
    {**ZCM,  "code": "BOI_YLD_REAL_10Y", "name": "Gov. bond yield, real 10 yr (zero coupon)", "series_id": "ZC_TSB_ZRD_10Y_MA"},
    {**MRTG, "code": "BOI_MRTG_CPI_ALL",   "name": "Mortgage rate: CPI-indexed, all tracks",   "series_id": "BNK_99034_LR_BIR_MRTG_1485"},
    {**MRTG, "code": "BOI_MRTG_CPI_FIXED", "name": "Mortgage rate: CPI-indexed, fixed",        "series_id": "BNK_99034_LR_BIR_MRTG_1492"},
    {**MRTG, "code": "BOI_MRTG_NIS_FIXED", "name": "Mortgage rate: unindexed, fixed",          "series_id": "BNK_99034_LR_BIR_MRTG_467"},
    {**MRTG, "code": "BOI_MRTG_FX_ALL",    "name": "Mortgage rate: FX-linked, all tracks",     "series_id": "BNK_99034_LR_BIR_MRTG_689"},
    {**MRTG, "code": "BOI_MRTG_PTI",       "name": "Mortgages: avg. repayment-to-income ratio", "series_id": "BNK_99034_LR_BIR_MRTG_155"},
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}


def fetch_series(flow: str, series_id: str, is_rate: bool) -> list[dict]:
    url = f"{BOI_BASE}/{flow}/1.0/{series_id}?format=csv&normalisefreq=M;mean"
    print(f"  GET {url}")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()

    lines = r.text.strip().splitlines()
    if len(lines) < 2:
        raise ValueError(f"Empty response for {series_id}")

    headers = lines[0].split(",")
    t_idx = headers.index("TIME_PERIOD")
    v_idx = headers.index("OBS_VALUE")

    rows = []
    for line in lines[1:]:
        cols = line.split(",")
        date = cols[t_idx].strip()
        try:
            val = float(cols[v_idx])
        except (ValueError, IndexError):
            continue
        if date and (is_rate or val > 0):
            rows.append({"date": date, "value": round(val, 6), "pct_year": None})

    rows.sort(key=lambda x: x["date"])

    if is_rate:
        return rows

    # Compute YoY %
    by_date = {r["date"]: r["value"] for r in rows}
    for row in rows:
        yr, mo = row["date"].split("-")
        prev = by_date.get(f"{int(yr) - 1}-{mo}")
        if prev:
            row["pct_year"] = round((row["value"] / prev - 1) * 100, 2)

    return rows


def main():
    parser = argparse.ArgumentParser(description="Bank of Israel series → boi_rates.json")
    parser.add_argument("--out", default=None,
                        help="Output path (default: boi_rates.json next to this script)")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = args.out or os.path.join(base_dir, "boi_rates.json")

    print("\nBank of Israel Updater")
    print(f"  Output: {out_path}\n")

    result = {"updated": datetime.now().strftime("%Y-%m-%d"), "series": []}

    for s in SERIES:
        print(f"[{s['flow']}/{s['series_id']}] {s['name']}")
        try:
            data = fetch_series(s["flow"], s["series_id"], s["rate"])
            print(f"  {len(data)} monthly observations  ({data[0]['date']} to {data[-1]['date']})")
            result["series"].append({
                "code":     s["code"],
                "name":     s["name"],
                "unit":     s["unit"],
                "category": s["category"],
                "data":     data,
            })
        except Exception as e:
            print(f"  [ERROR] {e}", file=sys.stderr)
            sys.exit(1)

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    size_kb = os.path.getsize(out_path) // 1024
    print(f"\n  Saved: {out_path}  ({size_kb} KB)")
    print(f"  Updated: {result['updated']}\n")


if __name__ == "__main__":
    main()
