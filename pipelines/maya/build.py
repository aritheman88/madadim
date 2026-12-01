"""Merge facts from all sources into per-company chart series for the site.

Source priority for the same (metric, period): ixbrl > sec > maya.
Periods are classified by length: 12 months = annual, 3 months = quarter,
6/9 months = year-to-date (used to derive missing quarters by subtraction).
"""
import datetime as dt
from collections import Counter, defaultdict

from common import METRICS

PRIORITY = {"ixbrl": 0, "sec": 1, "maya": 2}


def _d(s):
    return dt.date.fromisoformat(s)


def _months(start, end):
    return round(((_d(end) - _d(start)).days + 1) / 30.44)


def _qlabel(end):
    e = _d(end)
    return f"{e.year}-Q{(e.month - 1) // 3 + 1}"


def _close(a, b, tol=0.02):
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-9)


def reconcile(facts):
    """Resolve competing values before merging. Returns (facts, notes).

    1. MAYA: keep only the newest snapshot's value per period (snapshots are listed oldest first).
    2. iXBRL: the same period appears in several filings. Where they disagree and MAYA has the
       period, take the value closest to MAYA; a losing filing more than 10% off MAYA is "suspect"
       (an outlier among filings, not a restatement). Then, where filings disagree and MAYA does
       not have the period, take the newest NON-suspect filing; and a period reported only by a
       suspect filing, where MAYA disagrees, falls back to MAYA.
       (Seen: Malam-Team Q3-2026 tagged cost of sales as gross profit; Doral Q3-2026 operating profit.)
       Filings that merely use a different definition than MAYA (Priortech's "revenue" includes
       income from associates) never disagree with each other, so they are never marked suspect.
    3. Sign: a value within 15% of MAYA's magnitude but of opposite sign takes MAYA's sign.
       (Seen: Arbe 2025 pre-tax loss and Purple Biotech 2025 EPS tagged positive in their 20-Fs.)
    """
    groups = defaultdict(lambda: defaultdict(list))
    for f in facts:
        groups[(f["metric"], f["start"], f["end"])][f["source"]].append(f)
    notes, losses = [], Counter()

    def disagree(ix):
        newest = max(ix, key=lambda f: f["ref"])
        return not all(_close(f["value"], newest["value"], 0.005) for f in ix)

    # pass 1: MAYA keeps its newest snapshot; MAYA settles iXBRL disagreements and exposes outliers
    for key, by in groups.items():
        if "maya" in by:
            by["maya"] = by["maya"][-1:]
        maya = by["maya"][0] if "maya" in by else None
        ix = by.get("ixbrl", [])
        if maya and len(ix) > 1 and disagree(ix):
            pick = min(ix, key=lambda f: abs(f["value"] - maya["value"]))
            for f in ix:
                if not _close(f["value"], pick["value"], 0.005) and not _close(f["value"], maya["value"], 0.10):
                    losses[(f["ref"], key[0])] += 1
            notes.append(f"{key[0]} {key[1]}..{key[2]}: iXBRL filings disagree; kept {pick['ref']} "
                         f"({pick['value']:,.0f}, closest to MAYA)")
            by["ixbrl"] = [pick]
    # A filing caught wrong at least twice on one metric is distrusted for that metric (Malam:
    # systematic mis-tag). One miss is treated as a one-off typo (Bezeq Q2-2026 had a single bad
    # comparative): that value is rejected above, the filing's other values for the metric stay.
    # A filing that is systematically wrong on one metric is also distrusted on any other metric it
    # got wrong even once (Malam 2026-01-101239: gross profit x2, operating profit x1).
    sloppy = {ref for (ref, _), n in losses.items() if n >= 2}
    suspect = {k for k, n in losses.items() if n >= 2 or k[0] in sloppy}

    # pass 2: other disagreements -> newest filing that is not suspect
    for key, by in groups.items():
        ix = by.get("ixbrl", [])
        if len(ix) > 1:
            pool = [f for f in ix if (f["ref"], key[0]) not in suspect and f["ref"] not in sloppy]                 or [f for f in ix if (f["ref"], key[0]) not in suspect] or ix
            pick = max(pool, key=lambda f: f["ref"])
            if disagree(ix) and any((f["ref"], key[0]) in suspect for f in ix):
                notes.append(f"{key[0]} {key[1]}..{key[2]}: iXBRL filings disagree; kept {pick['ref']} "
                             f"({pick['value']:,.0f}), skipped suspect filing(s)")
            by["ixbrl"] = [pick]
    if suspect:
        notes.insert(0, "suspect iXBRL filing/metric (outlier vs other filings and MAYA): "
                        + ", ".join(f"{r} {m}" for r, m in sorted(suspect)))

    out = []
    for key, by in groups.items():
        maya = by["maya"][0] if "maya" in by else None
        ix1 = by["ixbrl"][0] if by.get("ixbrl") else None
        # A filing already caught wrong once on this metric, or a sloppy filing on any metric, gives
        # way to MAYA where they are >10% apart (Doral 2026-01-106508 re-tagged operating profit as
        # a before-depreciation subtotal; Malam 2026-01-101239 shifted tags by one line).
        tainted = ix1 and (ix1["ref"] in sloppy or (ix1["ref"], key[0]) in losses)
        if ix1 and (ix1["ref"], key[0]) not in suspect and tainted and maya \
                and not _close(ix1["value"], maya["value"], 0.10):
            notes.append(f"{key[0]} {key[1]}..{key[2]}: filing {ix1['ref']} was wrong elsewhere on "
                         f"this metric/filing ({ix1['value']:,.0f}); using MAYA ({maya['value']:,.0f})")
            del by["ixbrl"]
        elif ix1 and ix1["ref"] in sloppy and not maya and (ix1["ref"], key[0]) not in suspect:
            # only a sloppy filing reports it and nothing can confirm it (Malam 2026-01-101239 leases)
            notes.append(f"{key[0]} {key[1]}..{key[2]}: only sloppy filing {ix1['ref']} reports it "
                         f"({ix1['value']:,.0f}); dropped (unconfirmed)")
            del by["ixbrl"]
        elif ix1 and (ix1["ref"], key[0]) in suspect:
            if maya and not _close(ix1["value"], maya["value"]):
                notes.append(f"{key[0]} {key[1]}..{key[2]}: only suspect filing {ix1['ref']} "
                             f"reports it ({ix1['value']:,.0f}); using MAYA ({maya['value']:,.0f})")
                del by["ixbrl"]
            elif not maya:
                notes.append(f"{key[0]} {key[1]}..{key[2]}: only suspect filing {ix1['ref']} "
                             f"reports it ({ix1['value']:,.0f}); dropped (unconfirmed)")
                del by["ixbrl"]
        for src, fs in by.items():
            for f in fs:
                if src != "maya" and maya and f["value"] * maya["value"] < 0 \
                        and 0.85 <= abs(f["value"] / maya["value"]) <= 1.15:
                    notes.append(f"{key[0]} {key[1]}..{key[2]}: {src} sign flipped to match MAYA "
                                 f"({f['value']:,} -> {-f['value']:,})")
                    f = dict(f, value=-f["value"], sign_corrected=True)
                out.append(f)
    return out, notes


def cross_check(facts, tolerance=0.02):
    """List (metric, period, source values) where sources disagree by more than `tolerance`."""
    groups = defaultdict(dict)
    for f in facts:
        groups[(f["metric"], f["start"], f["end"], f["unit"])].setdefault(f["source"], f["value"])
    issues = []
    for (metric, start, end, _), vals in groups.items():
        if len(vals) > 1:
            if metric == "eps" and max(vals.values()) - min(vals.values()) <= 0.011:
                continue                           # MAYA rounds EPS to 2 decimals
            xs = [abs(v) for v in vals.values()]
            if max(xs) > 0 and (max(xs) - min(xs)) / max(xs) > tolerance:
                issues.append({"metric": metric, "start": start, "end": end, "values": vals})
    return issues


def merge(facts):
    """Dedupe to one fact per (metric, start, end), honouring source priority and a single unit per metric."""
    by_metric = defaultdict(list)
    for f in facts:
        by_metric[f["metric"]].append(f)
    merged = {}
    for metric, fs in by_metric.items():
        fs.sort(key=lambda f: PRIORITY[f["source"]])
        unit = fs[0]["unit"]                       # unit of the best source wins
        chosen = {}
        for f in fs:
            if f["unit"] != unit:
                continue
            chosen.setdefault((f["start"], f["end"]), f)  # first = highest priority
        merged[metric] = list(chosen.values())
    return merged


def _point(label, f, derived=False):
    p = {"period": label, "end": f["end"], "value": f["value"], "source": f["source"]}
    if derived:
        p["derived"] = True
    return p


def series(metric, fs):
    kind = METRICS[metric]["kind"]
    annual, quarterly, ytd = {}, {}, {}
    if kind == "stock":
        for f in fs:
            e = _d(f["end"])
            if (e.month, e.day) == (12, 31):
                annual[str(e.year)] = _point(str(e.year), f)
            if e.month in (3, 6, 9, 12) and (e + dt.timedelta(days=1)).day == 1:   # quarter-end date
                quarterly[_qlabel(f["end"])] = _point(_qlabel(f["end"]), f)
    else:
        groups = defaultdict(list)                 # fiscal-year start -> durations
        for f in fs:
            if not f["start"]:
                continue
            m = _months(f["start"], f["end"])
            if m == 12:
                annual[_d(f["end"]).year.__str__()] = _point(str(_d(f["end"]).year), f)
            elif m == 3:
                quarterly[_qlabel(f["end"])] = _point(_qlabel(f["end"]), f)
            if m in (6, 9):
                ytd[f"{_d(f['end']).year}-{m}M"] = _point(f"{_d(f['end']).year} {m}M", f)
            if m in (3, 6, 9, 12):
                groups[f["start"]].append((m, f))
        if kind == "flow":                         # derive missing quarters: YTD(k) - YTD(k-3)
            for start, items in groups.items():
                by_len = {m: f for m, f in items}
                for m in (6, 9, 12):
                    if m in by_len and (m - 3) in by_len:
                        cur, prev = by_len[m], by_len[m - 3]
                        lbl = _qlabel(cur["end"])
                        if lbl not in quarterly:
                            worst = max((cur["source"], prev["source"]), key=PRIORITY.get)
                            q = dict(cur, value=cur["value"] - prev["value"], source=worst)
                            quarterly[lbl] = _point(lbl, q, derived=True)
    srt = lambda d: [d[k] for k in sorted(d)]
    return {"annual": srt(annual), "quarterly": srt(quarterly), "ytd": srt(ytd)}


def company_payload(info, facts, people):
    facts, notes = reconcile(facts)
    merged = merge(facts)
    metrics = {}
    for metric, fs in merged.items():
        s = series(metric, fs)
        if not (s["annual"] or s["quarterly"] or s["ytd"]):
            continue
        metrics[metric] = {"label_he": METRICS[metric]["he"], "label_en": METRICS[metric]["en"],
                           "kind": METRICS[metric]["kind"], "unit": fs[0]["unit"], **s}
    sources = sorted({f["source"] for fs in merged.values() for f in fs}, key=PRIORITY.get)
    return {"info": {**info, "sources": sources, "built": dt.date.today().isoformat()},
            "metrics": metrics, "source_conflicts": cross_check(facts), "data_fixes": notes, **people}
