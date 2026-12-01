"""Fetch all sources for every company and write site JSON.

    python run.py            # all companies in universe.csv (built by discover.py)
    python run.py 281 604    # only these MAYA ids

Company list: universe.csv if present, else companies.csv. US tickers set by
hand in companies.csv override the auto-matched ones in universe.csv.
Outputs data/site/index.json and data/site/companies/<maya_id>.json.
A company that fails is logged and skipped; its previous site JSON is kept.
"""
import csv
import shutil
import sys
import time

import build
import src_bonds
import src_ixbrl
import src_maya
import src_sec
from common import RAW, ROOT, SITE, load_env, read_json, write_json


def load_companies():
    with open(ROOT / "companies.csv", encoding="utf-8") as f:
        manual = {r["maya_id"]: r for r in csv.DictReader(f)}
    uni = ROOT / "universe.csv"
    if not uni.exists():
        return list(manual.values())
    with open(uni, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if manual.get(r["maya_id"], {}).get("us_ticker"):
            r["us_ticker"] = manual[r["maya_id"]]["us_ticker"]
    known = {r["maya_id"] for r in rows}
    rows += [m for k, m in manual.items() if k not in known]
    return rows


def drop_incomplete_debt(facts):
    """The company has bonds on TASE. A filing that tags no bonds although an earlier filing did has an
    incomplete debt total (Danya Cebus 2021: 50M "debt" after 726M of bonds), so drop its totals."""
    has_bonds = {(f["end"], f["ref"]) for f in facts if f["metric"] == "bonds" and f["source"] == "ixbrl"}
    if not has_bonds:
        return facts
    first = min(e for e, _ in has_bonds)
    return [f for f in facts if not (f["source"] == "ixbrl" and f["metric"] in ("financial_debt", "net_debt")
                                     and f["end"] > first and (f["end"], f["ref"]) not in has_bonds)]


def main(only=None, offline=False):
    load_env()
    companies = [c for c in load_companies() if not only or c["maya_id"] in only]
    failed = []

    # 1) MAYA for everyone: details, snapshot (archived), interested parties, board
    raw = {}
    for i, c in enumerate(companies, 1):
        mid = c["maya_id"]
        if offline:
            cached = read_json(RAW / "maya" / f"{mid}.json")
            if cached:
                raw[mid] = cached
            continue
        try:
            raw[mid] = src_maya.fetch_company(mid)
        except Exception as e:                     # keep going; one bad company must not sink the run
            print(f"[maya] {mid} FAILED: {e}")
            failed.append(mid)
        if i % 25 == 0:
            print(f"[maya] {i}/{len(companies)}")
        time.sleep(0.5)

    # 2) iXBRL in one query for all covered companies
    covered = src_ixbrl.covered_corporate_numbers()
    corp_of = {mid: (r["details"] or {}).get("corporateNo") for mid, r in raw.items()}
    in_ixbrl = [corp_of[m] for m in corp_of if corp_of[m] in covered]
    print(f"[ixbrl] {len(in_ixbrl)} of {len(raw)} companies file iXBRL")
    rows = src_ixbrl.cached_rows() if offline else (src_ixbrl.search(in_ixbrl) if in_ixbrl else [])
    ixbrl_facts = src_ixbrl.facts_from_rows(rows)
    report = []

    # 3) SEC per dual-listed company, then build each company's JSON
    index = read_json(SITE / "index.json", {"companies": []})
    idx = {c["maya_id"]: c for c in index["companies"]}
    extra = {c["maya_id"]: c for c in companies}
    for mid in raw:
        c = extra[mid]
        d = raw[mid]["details"] or {}
        facts = list(src_maya.all_facts(mid))
        facts += ixbrl_facts.get(corp_of[mid], [])
        if c.get("us_ticker"):
            try:
                facts += src_sec.facts(c["us_ticker"], offline=offline)
            except Exception as e:
                print(f"[sec] {c['us_ticker']} FAILED: {e}")
            if not offline:
                time.sleep(0.2)                    # SEC fair-access: well under 10 req/s
        info = {"maya_id": mid, "name": d.get("name"), "long_name": d.get("longName"),
                "long_name_en": c.get("long_name_en") or None,
                "corporate_no": d.get("corporateNo"), "sector": d.get("sector"),
                "branch": d.get("branch"), "sub_branch": d.get("subBranch"),
                "is_dual": d.get("isDual"), "us_ticker": c.get("us_ticker") or None,
                "site": d.get("site")}
        bonds = src_bonds.company_bonds(mid, raw[mid], offline=offline)
        if bonds:
            facts = drop_incomplete_debt(facts)
        payload = build.company_payload(info, facts, src_maya.people(raw[mid]))
        payload["bonds"] = bonds
        write_json(SITE / "companies" / f"{mid}.json", payload)
        idx[mid] = {k: payload["info"][k] for k in ("maya_id", "name", "long_name", "long_name_en",
                                                      "corporate_no", "sub_branch", "sources")}
        idx[mid]["has_bonds"] = bool(payload["bonds"])
        idx[mid]["years"] = max((len(m["annual"]) for m in payload["metrics"].values()), default=0)
        if c.get("us_ticker") or corp_of[mid] in covered:
            print(f"  -> {mid} {d.get('name')}: sources={payload['info']['sources']}, "
                  f"up to {idx[mid]['years']} annual points")
        label = f"{mid} {d.get('name')}"
        report += [f"FIXED     {label} | {n}" for n in payload["data_fixes"]]
        report += [f"CONFLICT  {label} | {c_['metric']} {c_['start']}..{c_['end']} {c_['values']}"
                   for c_ in payload["source_conflicts"]]
    write_json(SITE / "index.json", {"companies": sorted(idx.values(), key=lambda x: x["name"] or "")})
    shutil.copy(ROOT / "web" / "index.html", SITE / "index.html")
    (ROOT / "source_conflicts.txt").write_text(
        "# FIXED = resolved automatically by build.reconcile(); CONFLICT = sources still disagree (shown: higher-priority source)\n"
        + "\n".join(report) + "\n", encoding="utf-8")
    print(f"{sum(r.startswith('FIXED') for r in report)} automatic fixes, "
          f"{sum(r.startswith('CONFLICT') for r in report)} remaining conflicts -> source_conflicts.txt")
    years = [v["years"] for v in idx.values()]
    print(f"done: {len(idx)} companies in index, {sum(y >= 3 for y in years)} with 3+ years of history")
    if failed:
        print(f"{len(failed)} companies failed (previous data kept): {failed}")
    return failed


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(set(args) or None, offline="--offline" in sys.argv)
