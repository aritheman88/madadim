"""
Export the full lobbyist-registry history (not just today's state) to
lobbyists_data.json for the madadim.net/lobbyists page, which lets the viewer
pick a date range and shows who represented whom at any point in it.

The registry tables (filled by the lobbybot repo's refresh_lobbyists.py) are
append-only with soft deletes, and lobbyist_events logs every add / remove /
re-add / firm change. From those this rebuilds, for every representation:

    (representing entity, client, lobbyist, representation type, [start, end))

where `end` is the first sample date the link was gone (exclusive; null =
still active). A link is cut where its lobbyist's permit lapsed or where the
lobbyist moved firm, so each piece is attributed to the right firm.

Dates are registry *sample* dates. The baseline sample is the earliest
first_seen (2026-08-04); the next sample is 2026-09-02, from which it's twice
a day. So "started 2026-09-02" means "somewhere between 08-04 and 09-02".

Lives in the madadim repo under pipelines/lobbyists/ (moved from
MyPythonScripts/knesset/lobbyists on 2026-12-01); refresh_all.py runs it. The
registry tables are filled by the lobbybot repo (lobbyists/refresh_lobbyists.py).
Needs DB_NAME, DB_USER, DB_PASSWORD, DB_HOST (DB_PORT) in the repo-root .env
(see .env.example).
"""

import json
import os
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

# ---- script-level variables ----
REPO = Path(__file__).resolve().parents[2]        # this file is <repo>/pipelines/lobbyists/
ENV_PATH = REPO / ".env"
OUTPUT_PATH = REPO / "lobbyists" / "lobbyists_data.json"

# Client names confirmed/judged to refer to the same entity, spelled inconsistently
# across different lobbyist pages. Map: variant -> canonical name.
# Kept in sync with create_lobbyist_network.py.
CLIENT_NAME_ALIASES = {
    'המכון הישראלי לאנרגיה וסביבה': 'המכון הישראלי לאנרגיה ולסביבה',
    "קאנדו דרונס בע''מ": 'חברת קאנדו דרונס בע"מ',
    'המכון לרפורמות מבניות': 'המכון האקדמי לרפורמות מבניות',
    'ידידי מגן דוד אדום בישראל': 'מגן דוד אדום בישראל',
}

# "שדלן עצמאי" -- a placeholder corp_number shared by unrelated independents.
INDEPENDENT_CORP_NUMBER = "512065194"

load_dotenv(dotenv_path=ENV_PATH)


def get_connection():
    return psycopg2.connect(
        dbname=os.getenv("DB_NAME"), user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"), host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", "5432"),
    )


def iso(d):
    return d.isoformat() if isinstance(d, (date, datetime)) else d


# ---- interval reconstruction -------------------------------------------------
def build_periods(first_seen, removal_date, events, key_desc, warnings):
    """
    events: [(event_date, kind)] in log order, kind in {'add', 'remove'}.
    -> [[start, end_or_None], ...]  (end exclusive)
    The row's own removal_date is authoritative for the final state.
    """
    periods, open_at = [], first_seen
    for d, kind in events:
        if kind == "add":
            if open_at is None:
                open_at = d
        else:
            if open_at is not None:
                if d > open_at:
                    periods.append([open_at, d])
                open_at = None
    if open_at is not None:
        if removal_date is not None:
            warnings.append(f"{key_desc}: open in events but removal_date={removal_date}")
            if removal_date > open_at:
                periods.append([open_at, removal_date])
        else:
            periods.append([open_at, None])
    elif removal_date is None:
        warnings.append(f"{key_desc}: closed in events but active in table")
    return periods


def intersect(a, b):
    """Intersect two sorted lists of [start, end|None) periods."""
    out = []
    for s1, e1 in a:
        for s2, e2 in b:
            s = max(s1, s2)
            ends = [x for x in (e1, e2) if x is not None]
            e = min(ends) if ends else None
            if e is None or e > s:
                out.append([s, e])
    return out


def fetch(conn):
    cur = conn.cursor()
    cur.execute("SELECT corp_number, corporation_name, is_independent FROM lobby_corporations")
    corps = {r[0]: {"name": r[1], "is_independent": r[2]} for r in cur.fetchall()}

    cur.execute("SELECT lobbyist_id, full_name, corp_number, is_independent, "
                "first_seen, removal_date FROM lobbyists")
    lobbyists = {r[0]: {"name": r[1], "corp": r[2], "is_independent": r[3],
                        "first_seen": r[4], "removal_date": r[5]} for r in cur.fetchall()}

    cur.execute("SELECT lobbyist_id, client_name, representation_type, first_seen, "
                "removal_date FROM lobby_clients")
    links = cur.fetchall()

    cur.execute("SELECT event_date, event_type, lobbyist_id, client_name, detail "
                "FROM lobbyist_events WHERE event_type IN ("
                "'lobbyist_added','lobbyist_removed','lobbyist_readded','lobbyist_corp_changed',"
                "'client_added','client_removed','client_readded') ORDER BY id")
    events = cur.fetchall()

    cur.execute("SELECT MIN(first_seen) FROM lobbyists")
    data_start = cur.fetchone()[0]
    cur.execute("SELECT MAX(run_date) FROM lobby_refresh_runs WHERE NOT dry_run")
    data_end = cur.fetchone()[0]
    cur.close()
    return corps, lobbyists, links, events, data_start, data_end


def main():
    conn = get_connection()
    try:
        corps, lobbyists, links, events, data_start, data_end = fetch(conn)
    finally:
        conn.close()
    print(f"Loaded {len(lobbyists)} lobbyists, {len(links)} client links, "
          f"{len(events)} events; data {data_start} .. {data_end}")

    warnings = []
    lob_ev = defaultdict(list)       # lid -> [(date, add/remove)]
    corp_moves = defaultdict(list)   # lid -> [(date, old_corp, new_corp)]
    link_ev = defaultdict(list)      # (lid, client_name) -> [(date, add/remove)]
    for d, typ, lid, cname, detail in events:
        if typ == "lobbyist_corp_changed":
            old, new = [x.strip() for x in (detail or "").split("->")]
            corp_moves[lid].append((d, None if old == "None" else old,
                                    None if new == "None" else new))
        elif typ.startswith("lobbyist_"):
            lob_ev[lid].append((d, "remove" if typ.endswith("removed") else "add"))
        else:
            link_ev[(lid, cname)].append((d, "remove" if typ.endswith("removed") else "add"))

    # ---- entity a lobbyist belongs to, per firm-segment ----
    entities = {}

    def entity_for(lid, corp):
        lob = lobbyists[lid]
        c = corps.get(corp) if corp else None
        independent = (corp is None or corp == INDEPENDENT_CORP_NUMBER
                       or (c and c["is_independent"]))
        if independent:
            eid, name = f"IND_{lid}", lob["name"]
        else:
            eid, name = corp, (c["name"] if c else corp)
        entities.setdefault(eid, {"id": eid, "name": name,
                                  "is_independent": bool(independent)})
        return eid

    # lobbyist -> [(entity_id, [periods])], permit periods split at firm moves
    lob_segments = {}
    lob_out = []
    for lid, lob in lobbyists.items():
        permit = build_periods(lob["first_seen"], lob["removal_date"], lob_ev[lid],
                               f"lobbyist {lid}", warnings)
        moves = sorted(corp_moves[lid])
        # firm timeline: initial corp = the "old" side of the first move
        bounds = [(lob["first_seen"], moves[0][1] if moves else lob["corp"])]
        for d, _old, new in moves:
            bounds.append((d, new))
        segs = []
        for i, (s, corp) in enumerate(bounds):
            e = bounds[i + 1][0] if i + 1 < len(bounds) else None
            piece = intersect(permit, [[s, e]])
            if piece:
                segs.append((entity_for(lid, corp), piece))
        lob_segments[lid] = segs
        for eid, piece in segs:
            lob_out.append({"name": lob["name"], "entity_id": eid,
                            "periods": [[iso(s), iso(e)] for s, e in piece]})

    # ---- client links, cut by the lobbyist's firm segments ----
    link_out = []
    for lid, cname, rep, first_seen, removal_date in links:
        periods = build_periods(first_seen, removal_date, link_ev[(lid, cname)],
                                f"link {lid}/{cname}", warnings)
        client = CLIENT_NAME_ALIASES.get(cname, cname)
        for eid, seg in lob_segments.get(lid, []):
            piece = intersect(periods, seg)
            if piece:
                link_out.append({"entity_id": eid, "client_name": client,
                                 "lobbyist": lobbyists[lid]["name"],
                                 "representation_type": rep,
                                 "periods": [[iso(s), iso(e)] for s, e in piece]})

    used = {l["entity_id"] for l in link_out} | {l["entity_id"] for l in lob_out}
    ent_out = sorted((e for e in entities.values() if e["id"] in used),
                     key=lambda e: str(e["id"]))
    lob_out.sort(key=lambda l: (str(l["entity_id"]), l["name"]))
    link_out.sort(key=lambda l: (str(l["entity_id"]), l["client_name"], l["lobbyist"]))

    for w in warnings[:20]:
        print("  WARN", w)
    if len(warnings) > 20:
        print(f"  ... {len(warnings) - 20} more warnings")

    output = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "data_start": iso(data_start),
        "data_end": iso(data_end),
        "entities": ent_out,
        "lobbyists": lob_out,
        "links": link_out,
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    active = sum(1 for l in link_out if l["periods"][-1][1] is None)
    print(f"Wrote {len(ent_out)} entities, {len(lob_out)} lobbyist segments, "
          f"{len(link_out)} links ({active} active now) to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
