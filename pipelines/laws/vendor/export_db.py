"""Write the law book as one sqlite file for the web viewer (data/raw/explorer.db).

The faults come from the same proved tuples the Lean files state, not from the
CSV rows. The file is ready for `turso db create --from-file`: WAL journal,
4 KB pages, no auto-vacuum, and no journal file beside it.
"""
import collections
import contextlib
import hashlib
import json
import os
import pathlib
import sqlite3

TOP = 40  # most-cited laws kept for the home page map

SCHEMA = """
CREATE TABLE law (
  pageid INTEGER PRIMARY KEY, page_title TEXT NOT NULL, display_title TEXT NOT NULL,
  year INTEGER, revid INTEGER NOT NULL, timestamp TEXT NOT NULL, provisions INTEGER NOT NULL,
  cites INTEGER NOT NULL, cited_by INTEGER NOT NULL,
  faults_internal INTEGER NOT NULL, faults_external INTEGER NOT NULL,
  faults_cross INTEGER NOT NULL, faults_borrowed INTEGER NOT NULL);
CREATE TABLE provision (
  pageid INTEGER NOT NULL, ordinal INTEGER NOT NULL, kind TEXT NOT NULL, anchor TEXT NOT NULL,
  number TEXT NOT NULL, heading TEXT NOT NULL, amendment TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE fault (
  pageid INTEGER NOT NULL, kind TEXT NOT NULL, site TEXT NOT NULL, ordinal INTEGER,
  target_law TEXT NOT NULL, target_pageid INTEGER, target_anchor TEXT NOT NULL, shown TEXT NOT NULL);
CREATE TABLE citation (from_pageid INTEGER NOT NULL, to_pageid INTEGER NOT NULL, refs INTEGER NOT NULL);
CREATE TABLE publication (
  pageid INTEGER NOT NULL, ordinal INTEGER NOT NULL, citation TEXT NOT NULL, label TEXT NOT NULL,
  url TEXT NOT NULL);
CREATE TABLE top_cited (rank INTEGER PRIMARY KEY, pageid INTEGER NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Turso meters rows scanned, so every per-law lookup goes through an index.
INDEXES = """
CREATE UNIQUE INDEX provision_law ON provision (pageid, ordinal);
CREATE INDEX fault_law ON fault (pageid);
CREATE UNIQUE INDEX citation_from ON citation (from_pageid, to_pageid);
CREATE INDEX citation_to ON citation (to_pageid);
CREATE INDEX publication_law ON publication (pageid, ordinal);
"""


def tree_digest(roots, h=None):
    """sha256 over every given file and every file under the given directories:
    paths and contents. A root that does not exist adds nothing."""
    h = h or hashlib.sha256()
    for root in roots:
        parent = os.path.dirname(os.path.abspath(root))
        files = [root] if os.path.isfile(root) else sorted(
            os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs)
        for path in files:
            h.update(os.path.relpath(path, parent).encode() + b"\0")
            with open(path, "rb") as f:
                h.update(f.read())
            h.update(b"\0")
    return h.hexdigest()


def output_digest(roots):
    """tree_digest of the given roots, seeded with this exporter's source, so a
    database from an older exporter no longer matches."""
    h = hashlib.sha256()
    with open(__file__, "rb") as f:
        h.update(f.read() + b"\0")
    return tree_digest(roots, h)


def read_meta(path):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")}


def placement(provisions):
    """Where a fault is drawn: at(site, shown, by_row) -> provision ordinal, or None.

    A site holds its anchored provision and the unanchored ones after it, as the
    parser walks them: references keep their site across anchored table rows,
    definitions (by_row) do not. The one provision there whose text shows the
    reference holds the fault; otherwise the provision the site names, when only
    one does."""
    holder = collections.defaultdict(list)
    spans = {False: collections.defaultdict(list), True: collections.defaultdict(list)}
    site = {False: "פתיח", True: "פתיח"}
    for i, p in enumerate(provisions):
        if p["anchor"]:
            holder[p["anchor"]].append(i)
            site[True] = p["anchor"]
            if p["kind"] != "row":
                site[False] = p["anchor"]
        for by_row in spans:
            spans[by_row][site[by_row]].append(i)
    if provisions and provisions[0]["kind"] == "preamble":
        holder["פתיח"].append(0)

    def at(site, shown, by_row=False):
        hits = [i for i in spans[by_row].get(site, ()) if shown and shown in provisions[i]["text"]]
        if len(hits) == 1:
            return hits[0]
        return holder[site][0] if len(holder.get(site, ())) == 1 else None
    return at


def fault_rows(o, rows, pageid_of):
    """The law's proved faults, each with the CSV row written beside it for display."""
    at = placement(o["doc"]["provisions"])
    pid = o["law"]["pageid"]
    for (site, anchor), row in zip(o["int_faults"], rows["internal"], strict=True):
        yield pid, "internal", site, at(site, row[2]), "", None, anchor, row[2]
    for (site, law), row in zip(o["ext_faults"], rows["external"], strict=True):
        yield pid, "external", site, at(site, row[2]), law, None, "", row[2]
    for (site, law, anchor), row in zip(o["cross_faults"], rows["cross"], strict=True):
        yield pid, "cross", site, at(site, row[3]), law, pageid_of[law], anchor, row[3]
    for (site, law, key), row in zip(o["borrow_faults"], rows["borrowed"], strict=True):
        yield pid, "borrowed", site, at(site, row[2], by_row=True), law, pageid_of[law], key, row[2]


def write_export(out, rows, stats, path, digest):
    laws = sorted(out.values(), key=lambda o: o["law"]["pageid"])
    pageid_of = {o["law"]["title"]: o["law"]["pageid"] for o in laws}
    by_law = collections.defaultdict(lambda: collections.defaultdict(list))
    for kind, table in rows.items():
        for row in table:
            by_law[row[0]][kind].append(row)

    pairs = collections.Counter()
    for o in laws:
        src = o["law"]["pageid"]
        for _, target, _ in o["ext_refs"]:
            dst = pageid_of.get(target)
            if dst is not None and dst != src:
                pairs[src, dst] += 1
    cites, cited_by = collections.Counter(), collections.Counter()
    for src, dst in pairs:
        cites[src] += 1
        cited_by[dst] += 1

    tmp = path + ".tmp"
    for p in (tmp, tmp + "-wal", tmp + "-shm", tmp + "-journal"):
        pathlib.Path(p).unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.execute("PRAGMA page_size = 4096")  # before the first table
    db.execute("PRAGMA auto_vacuum = 0")
    db.executescript(SCHEMA)
    with db:
        for o in laws:
            pid, doc = o["law"]["pageid"], o["doc"]
            n = {k: len(o[k]) for k in ("int_faults", "ext_faults", "cross_faults", "borrow_faults")}
            db.execute("INSERT INTO law VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (pid, o["law"]["title"], o["title"], o["year"], o["law"]["revid"],
                        o["law"]["timestamp"], len(doc["provisions"]), cites[pid], cited_by[pid],
                        n["int_faults"], n["ext_faults"], n["cross_faults"], n["borrow_faults"]))
            db.executemany("INSERT INTO provision VALUES (?,?,?,?,?,?,?,?)",
                           [(pid, i, p["kind"], p["anchor"], p["number"], p["heading"], p["amendment"],
                             p["text"]) for i, p in enumerate(doc["provisions"])])
            db.executemany("INSERT INTO publication VALUES (?,?,?,?,?)",
                           [(pid, i, *pub) for i, pub in enumerate(doc["publications"])])
            db.executemany("INSERT INTO fault VALUES (?,?,?,?,?,?,?,?)",
                           fault_rows(o, by_law[o["law"]["title"]], pageid_of))
        db.executemany("INSERT INTO citation VALUES (?,?,?)",
                       [(s, d, n) for (s, d), n in sorted(pairs.items())])
        top = sorted(laws, key=lambda o: (-cited_by[o["law"]["pageid"]], o["law"]["title"]))[:TOP]
        db.executemany("INSERT INTO top_cited VALUES (?,?)",
                       [(i + 1, o["law"]["pageid"]) for i, o in enumerate(top)])
        db.executemany("INSERT INTO meta VALUES (?,?)",
                       [(k, json.dumps(v, ensure_ascii=False)) for k, v in
                        sorted({**stats, "digest": digest}.items())])
        db.executescript(INDEXES)
    db.execute("PRAGMA journal_mode = WAL")
    db.close()
    for p in (path + "-wal", path + "-shm"):
        pathlib.Path(p).unlink(missing_ok=True)
    os.replace(tmp, path)
