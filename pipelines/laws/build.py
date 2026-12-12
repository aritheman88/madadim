"""Build the Israeli law corpus from a Hebrew Wikisource dump.

    python build.py extract <dump.xml.bz2>   dump -> data/raw/laws.jsonl, titles.txt
    python build.py db                       laws.jsonl -> data/laws.db (SQLite + FTS5)
    python build.py web                      laws.db -> ../../laws/data/ (static JSON for madadim.net/laws)
    python build.py search                   laws.db -> data/laws_search.db (full-text index for the site)
    python build.py all <dump.xml.bz2>       all four

The wiki markup is parsed by vendor/wikitext.py and vendor/generate.py:analyze(), copied
unchanged from github.com/kaminskypavel/lean-israeli-law (Apache-2.0, commit in
vendor/UPSTREAM_COMMIT). The law text is CC BY-SA 4.0, credited to Hebrew Wikisource.
"""
import bz2
import collections
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))

RAW = os.path.join(HERE, "data", "raw")
DB = os.path.join(HERE, "data", "laws.db")
WEB = os.path.normpath(os.path.join(HERE, "..", "..", "laws", "data"))
MARK = "{{ח:התחלה}}"


# ---------------------------------------------------------------- extract

def extract(src):
    """Same selection as upstream tools/load_dump.py (every main-namespace page whose
    text has {{ח:התחלה}}), minus its sha1 pin, so any monthly dump works."""
    laws, titles, redirects = [], [], {}
    ns = ""
    with bz2.open(src, "rb") as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if not ns and el.tag.startswith("{"):
                ns = el.tag.split("}")[0] + "}"
            if el.tag.rsplit("}", 1)[-1] != "page":
                continue
            if el.findtext(f"{ns}ns") == "0":
                title = el.findtext(f"{ns}title")
                titles.append(title)
                red, rev = el.find(f"{ns}redirect"), el.find(f"{ns}revision")
                if red is not None:
                    redirects.setdefault(red.get("title"), []).append(title)
                elif rev is not None:
                    text = rev.findtext(f"{ns}text") or ""
                    if MARK in text:
                        laws.append(dict(pageid=int(el.findtext(f"{ns}id")), title=title,
                                         revid=int(rev.findtext(f"{ns}id")),
                                         timestamp=rev.findtext(f"{ns}timestamp"),
                                         redirects=[], wikitext=text))
            el.clear()
    by_title = {l["title"]: l for l in laws}
    for target, names in redirects.items():
        law_title, _, anchor = target.partition("#")
        if law_title in by_title:
            by_title[law_title]["redirects"] += [f"{n}\t{anchor}" if anchor else n for n in names]
    laws.sort(key=lambda l: l["pageid"])
    os.makedirs(RAW, exist_ok=True)
    with open(os.path.join(RAW, "laws.jsonl"), "w", encoding="utf-8") as out:
        for l in laws:
            out.write(json.dumps(l, ensure_ascii=False) + "\n")
    with open(os.path.join(RAW, "titles.txt"), "w", encoding="utf-8") as out:
        out.write("\n".join(sorted(titles)) + "\n")
    m = re.search(r"(\d{8})", os.path.basename(src))
    with open(os.path.join(RAW, "dump.json"), "w", encoding="utf-8") as out:
        json.dump({"file": os.path.basename(src), "date": m.group(1) if m else ""}, out)
    print(f"extract: {len(laws)} laws, {len(titles)} main-namespace titles")


# ---------------------------------------------------------------- db

SCHEMA = """
CREATE TABLE law (
  pageid INTEGER PRIMARY KEY, page_title TEXT NOT NULL, title TEXT NOT NULL, year INTEGER,
  kind TEXT NOT NULL, revid INTEGER NOT NULL, timestamp TEXT NOT NULL,
  provisions INTEGER NOT NULL, chars INTEGER NOT NULL, definitions INTEGER NOT NULL,
  cites INTEGER NOT NULL, cited_by INTEGER NOT NULL);
CREATE TABLE provision (
  pageid INTEGER NOT NULL, ordinal INTEGER NOT NULL, kind TEXT NOT NULL, anchor TEXT NOT NULL,
  number TEXT NOT NULL, heading TEXT NOT NULL, amendment TEXT NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (pageid, ordinal));
CREATE TABLE definition (pageid INTEGER NOT NULL, term TEXT NOT NULL, key TEXT NOT NULL, site TEXT NOT NULL);
-- a reference from a section of one law to another law (to_anchor '' = the law as a whole);
-- to_pageid NULL = the cited page is not in the corpus (to_title says what was cited)
CREATE TABLE ref (from_pageid INTEGER NOT NULL, from_site TEXT NOT NULL, to_pageid INTEGER,
  to_title TEXT NOT NULL, to_anchor TEXT NOT NULL);
-- a reference inside one law: site -> anchor; found = the anchor exists
CREATE TABLE internal_ref (pageid INTEGER NOT NULL, from_site TEXT NOT NULL, to_anchor TEXT NOT NULL, found INTEGER NOT NULL);
-- "כהגדרתו ב..." : a term one law borrows from another; found = the cited law defines it
CREATE TABLE borrow (from_pageid INTEGER NOT NULL, site TEXT NOT NULL, term TEXT NOT NULL,
  to_pageid INTEGER NOT NULL, found INTEGER NOT NULL);
CREATE TABLE publication (pageid INTEGER NOT NULL, ordinal INTEGER NOT NULL, citation TEXT NOT NULL,
  label TEXT NOT NULL, url TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIRTUAL TABLE provision_fts USING fts5(heading, text, content='provision',
  tokenize='unicode61 remove_diacritics 2');
"""
INDEXES = """
CREATE INDEX definition_law ON definition (pageid);
CREATE INDEX definition_key ON definition (key);
CREATE INDEX ref_from ON ref (from_pageid);
CREATE INDEX ref_to ON ref (to_pageid);
CREATE INDEX internal_ref_law ON internal_ref (pageid);
CREATE INDEX borrow_from ON borrow (from_pageid);
CREATE INDEX borrow_to ON borrow (to_pageid);
CREATE INDEX law_title ON law (title);
"""


def law_kind(title):
    for word, kind in (("חוק־יסוד:", "basic"), ("חוק-יסוד:", "basic"), ("חוק יסוד:", "basic"),
                       ("תקנות", "regulation"), ("צו ", "order"), ("פקודת", "ordinance"),
                       ("פקודה", "ordinance"), ("חוק", "law"), ("החוק", "law"),
                       ("כללי", "rules"), ("כללים", "rules"), ("הודע", "notice"),
                       ("אכרז", "proclamation"), ("הכרז", "proclamation"), ("מנשר", "proclamation"),
                       ("אמנה", "treaty"), ("הסכם", "treaty")):
        if title.startswith(word):
            return kind
    return "other"


def build_db():
    import generate  # vendor/
    from wikitext import norm
    t0 = time.time()
    with open(os.path.join(RAW, "laws.jsonl"), encoding="utf-8") as f:
        laws = [json.loads(l) for l in f]
    with open(os.path.join(RAW, "titles.txt"), encoding="utf-8") as f:
        all_titles = {norm(t) for t in f.read().split("\n")}
    _, out, _, stats = generate.analyze(laws, all_titles)
    print(f"analyze: {len(out)} laws in {time.time() - t0:.0f}s")
    pageid_of = {o["law"]["title"]: o["law"]["pageid"] for o in out.values()}

    refs, pairs = [], collections.Counter()
    for o in out.values():
        src = o["law"]["pageid"]
        anchored = collections.defaultdict(list)  # (site, target) -> anchors, in order
        for site, target, anchor, _ in o["cross"]:
            anchored[site, target].append(anchor)
        for site, target, _ in o["ext_refs"]:
            dst = pageid_of.get(target)
            a = anchored[site, target].pop(0) if anchored.get((site, target)) else ""
            refs.append((src, site, dst, target, a))
            if dst is not None and dst != src:
                pairs[src, dst] += 1
    cites, cited_by = collections.Counter(), collections.Counter()
    for s, d in pairs:
        cites[s] += 1
        cited_by[d] += 1

    tmp = DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    with db:
        for o in sorted(out.values(), key=lambda o: o["law"]["pageid"]):
            pid, doc = o["law"]["pageid"], o["doc"]
            provs = doc["provisions"]
            db.execute("INSERT INTO law VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (pid, o["law"]["title"], o["title"], o["year"], law_kind(o["title"]),
                        o["law"]["revid"], o["law"]["timestamp"], len(provs),
                        sum(len(p["text"]) for p in provs), len(doc["definitions"]),
                        cites[pid], cited_by[pid]))
            db.executemany("INSERT INTO provision VALUES (?,?,?,?,?,?,?,?)",
                           [(pid, i, p["kind"], p["anchor"], p["number"], p["heading"], p["amendment"], p["text"])
                            for i, p in enumerate(provs)])
            db.executemany("INSERT INTO definition VALUES (?,?,?,?)",
                           [(pid, t, k, s) for t, k, s in doc["definitions"]])
            db.executemany("INSERT INTO internal_ref VALUES (?,?,?,?)",
                           [(pid, s, a, int(p < len(o["anchors"]))) for s, a, p in o["int_refs"]])
            db.executemany("INSERT INTO borrow VALUES (?,?,?,?,?)",
                           [(pid, s, k, pageid_of[t],
                             int(p < len(out[t]["doc"]["definitions"]))) for s, t, k, p in o["borrows"]])
            db.executemany("INSERT INTO publication VALUES (?,?,?,?,?)",
                           [(pid, i, *pub) for i, pub in enumerate(doc["publications"])])
        db.executemany("INSERT INTO ref VALUES (?,?,?,?,?)", refs)
        with open(os.path.join(RAW, "dump.json"), encoding="utf-8") as f:
            dump = json.load(f)
        meta = {**stats, "dump": dump, "built": time.strftime("%Y-%m-%d")}
        db.executemany("INSERT INTO meta VALUES (?,?)",
                       [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()])
        db.execute("INSERT INTO provision_fts(provision_fts) VALUES ('rebuild')")
        db.executescript(INDEXES)
    db.execute("VACUUM")
    db.close()
    os.replace(tmp, DB)
    print(f"db: {DB} ({os.path.getsize(DB) / 2**20:.0f} MB) in {time.time() - t0:.0f}s")


# ---------------------------------------------------------------- web

def build_web():
    db = sqlite3.connect(DB)
    os.makedirs(os.path.join(WEB, "law"), exist_ok=True)
    laws = db.execute("SELECT pageid, title, page_title, year, kind, revid, timestamp, provisions, chars, "
                      "definitions, cites, cited_by FROM law ORDER BY title").fetchall()
    title_of = {r[0]: r[1] for r in laws}
    index = [dict(id=r[0], t=r[1], y=r[3], k=r[4], n=r[7], c=r[8], o=r[10], i=r[11]) for r in laws]
    meta = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")}
    with open(os.path.join(WEB, "index.json"), "w", encoding="utf-8") as f:
        json.dump(dict(meta=dict(dump=meta["dump"], built=meta["built"], laws=len(laws),
                                 provisions=meta["provisions"], definitions=meta["definitions"],
                                 external=meta["external"]), laws=index),
                  f, ensure_ascii=False, separators=(",", ":"))

    def grouped(rows):
        """[(other law, site-in-this-law, anchor-in-other-law)] -> [{id, refs: [[site, anchor], ...]}]"""
        g = collections.OrderedDict()
        for other, site, anchor in rows:
            g.setdefault(other, []).append([site, anchor])
        return [dict(id=k, refs=v) for k, v in sorted(g.items(), key=lambda kv: -len(kv[1]))]

    for pid, title, page_title, year, kind, revid, ts, *_ in laws:
        provs = db.execute("SELECT kind, anchor, number, heading, amendment, text FROM provision "
                           "WHERE pageid=? ORDER BY ordinal", (pid,)).fetchall()
        out_refs = db.execute("SELECT to_pageid, from_site, to_anchor FROM ref WHERE from_pageid=? "
                              "AND to_pageid IS NOT NULL AND to_pageid<>?", (pid, pid)).fetchall()
        missing = db.execute("SELECT DISTINCT to_title FROM ref WHERE from_pageid=? AND to_pageid IS NULL",
                             (pid,)).fetchall()
        in_refs = db.execute("SELECT from_pageid, to_anchor, from_site FROM ref WHERE to_pageid=? "
                             "AND from_pageid<>?", (pid, pid)).fetchall()
        defs = db.execute("SELECT term, site FROM definition WHERE pageid=?", (pid,)).fetchall()
        borrows = db.execute("SELECT site, term, to_pageid, found FROM borrow WHERE from_pageid=?", (pid,)).fetchall()
        lent = db.execute("SELECT from_pageid, term, site FROM borrow WHERE to_pageid=? AND from_pageid<>?",
                          (pid, pid)).fetchall()
        pubs = db.execute("SELECT citation, label, url FROM publication WHERE pageid=? ORDER BY ordinal",
                          (pid,)).fetchall()
        doc = dict(id=pid, t=title, page=page_title, y=year, k=kind, rev=revid, ts=ts,
                   p=[list(p) for p in provs], defs=[list(d) for d in defs],
                   out=grouped(out_refs), missing=[m[0] for m in missing],
                   # incoming: other law's site -> anchor here; stored as [anchor here, site there]
                   inc=grouped(in_refs),
                   borrows=[list(b) for b in borrows], lent=[list(l) for l in lent],
                   pubs=[list(p) for p in pubs])
        with open(os.path.join(WEB, "law", f"{pid}.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    total = sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fs in os.walk(WEB) for fn in fs)
    print(f"web: {len(laws)} laws -> {WEB} ({total / 2**20:.0f} MB)")


def build_search():
    """data/laws_search.db for the site's full-text search (Lambda madadim-laws-search): every
    provision's heading + text, normalized (textnorm.norm), in an FTS5 trigram index, so any
    substring of 3+ characters is an index lookup (2 characters: a scan, under a second)."""
    from textnorm import norm
    out = os.path.join(HERE, "data", "laws_search.db")
    if os.path.exists(out):
        os.remove(out)
    t = time.time()
    src = sqlite3.connect(DB)
    db = sqlite3.connect(out)
    db.executescript("""
      CREATE VIRTUAL TABLE t USING fts5(text, tokenize='trigram', detail=none);
      CREATE TABLE prov (id INTEGER PRIMARY KEY, pageid INTEGER NOT NULL, i INTEGER NOT NULL,
                         anchor TEXT NOT NULL, number TEXT NOT NULL);""")
    rows = src.execute("SELECT pageid, anchor, number, heading, text, "
                       "ROW_NUMBER() OVER (PARTITION BY pageid ORDER BY ordinal) - 1 "
                       "FROM provision ORDER BY pageid, ordinal")
    n = 0
    for n, (pid, anchor, number, heading, text, i) in enumerate(rows, 1):
        db.execute("INSERT INTO prov VALUES (?, ?, ?, ?, ?)", (n, pid, i, anchor, number))
        db.execute("INSERT INTO t(rowid, text) VALUES (?, ?)", (n, norm((heading + " " if heading else "") + text)))
    db.commit()
    db.execute("INSERT INTO t(t) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"search: {n} provisions -> {out} ({os.path.getsize(out) / 2**20:.0f} MB, {time.time() - t:.0f}s)")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd in ("extract", "all"):
        extract(sys.argv[2])
    if cmd in ("db", "all"):
        build_db()
    if cmd in ("web", "all"):
        build_web()
    if cmd in ("search", "all"):
        build_search()
    if cmd not in ("extract", "db", "web", "search", "all"):
        sys.exit(__doc__)
