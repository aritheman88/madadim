"""MCP server over data/laws.db: lets Claude research Israeli law from the full text.

Run (stdio):  .venv/Scripts/python server.py
Register with Claude Code:
  claude mcp add israeli-law -- <abs path>/.venv/Scripts/python.exe <abs path>/server.py

Every tool reads the local SQLite file built by build.py; nothing leaves the machine.
"""
import os
import re
import sqlite3
import sys

from mcp.server.mcpserver import MCPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))
from wikitext import match_key  # noqa: E402  (same term key the corpus was built with)

DB = os.environ.get("LAWS_DB", os.path.join(HERE, "data", "laws.db"))

INSTRUCTIONS = """You are researching Israeli legislation from the full text of every law, ordinance,
regulation and order in Hebrew Wikisource's Open Law Book (ספר החוקים הפתוח).
How to work:
- Find the law with find_law, read its outline with get_law, then read the actual sections with
  get_sections before stating what a provision says. Never answer from memory alone.
- search_text runs full-text search over every provision. Hebrew words carry prefixes (ו, ה, ב, ל, מ, ש, כ);
  the tool expands them by default. Try synonyms and several phrasings.
- Follow relationships: citations shows which sections of other laws a section cites and which laws cite it;
  define shows where a term is defined and which laws borrow that definition ("כהגדרתו ב...").
- Always cite law title and section number for every claim. Quote the operative words.
- The text is the Wikisource copy, not the official Reshumot text, and may lag recent amendments
  (each law carries its revision date). Say so when it matters. This is not legal advice."""

mcp = MCPServer("israeli-law", instructions=INSTRUCTIONS)
_db = None


def db():
    global _db
    if _db is None:
        _db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False)
    return _db


def fold(s):
    s = re.sub(r"[֑-ׇ]", "", s or "")
    s = re.sub(r"[״\"”“׳'’]", "", s)
    return re.sub(r"\s+", " ", re.sub(r"[־–—\-]", " ", s)).strip()


_titles = None


def titles():
    global _titles
    if _titles is None:
        _titles = [(pid, t, fold(t), k, y, n, ci) for pid, t, k, y, n, ci in
                   db().execute("SELECT pageid, title, kind, year, provisions, cited_by FROM law")]
    return _titles


def resolve(law):
    """A pageid, or a title (exact or the best folded match). Returns (pageid, title) or raises."""
    law = str(law).strip()
    if law.isdigit():
        r = db().execute("SELECT pageid, title FROM law WHERE pageid=?", (int(law),)).fetchone()
        if r:
            return r
    f = fold(law)
    words = f.split()
    hits = [t for t in titles() if all(w in t[2] for w in words)]
    if not hits:
        raise ValueError(f"No law matches {law!r}. Use find_law to search titles.")
    hits.sort(key=lambda t: (t[2] != f, not t[2].startswith(f), -t[6], len(t[2])))
    return hits[0][0], hits[0][1]


def anchor_of(sec):
    """'5', '5א', 'סעיף 5', 'תוספת ראשונה' -> the stored anchor form."""
    sec = str(sec).strip()
    return f"סעיף {sec}" if re.match(r"^\d", sec) else sec


def title_of(pid):
    r = db().execute("SELECT title FROM law WHERE pageid=?", (pid,)).fetchone()
    return r[0] if r else f"#{pid}"


@mcp.tool()
def find_law(query: str, kind: str = "", limit: int = 20) -> str:
    """Search law titles. kind (optional): basic, law, ordinance, regulation, order, rules, notice,
    proclamation, treaty, other. Results are sorted with the most-cited laws first."""
    words = fold(query).split()
    hits = [t for t in titles() if (not kind or t[3] == kind) and all(w in t[2] for w in words)]
    hits.sort(key=lambda t: (-t[6], t[1]))
    if not hits:
        return "No titles match. Try fewer or shorter words, or search_text for the content."
    lines = [f"{len(hits)} matches" + (f" (showing {limit})" if len(hits) > limit else "")]
    lines += [f"- [{pid}] {t} — {k}, {n} provisions, cited by {ci} laws" for pid, t, _, k, y, n, ci in hits[:limit]]
    return "\n".join(lines)


def fts_query(q, expand):
    if not expand or re.search(r'\b(AND|OR|NOT|NEAR)\b|["*()]', q):
        return q  # the caller wrote FTS5 syntax
    parts = []
    for w in fold(q).split():
        w = w.replace('"', "")
        if not w:
            continue
        variants = [w] + [p + w for p in ("ה", "ו", "ב", "ל", "מ", "ש", "כ", "וה", "שה", "וב", "ול", "מה", "בה", "לה")]
        parts.append("(" + " OR ".join(f'"{v}"' for v in variants) + ")")
    return " AND ".join(parts)


@mcp.tool()
def search_text(query: str, law: str = "", limit: int = 15, expand_prefixes: bool = True) -> str:
    """Full-text search over every provision of every law (or of one law, by id or title).
    All words must appear in the same provision. Hebrew prefixes are expanded by default;
    set expand_prefixes=False, or write FTS5 syntax ("exact phrase", OR, NEAR, prefix*), for precise queries."""
    q = fts_query(query, expand_prefixes)
    sql = ("SELECT p.pageid, l.title, p.anchor, p.number, p.heading, "
           "snippet(provision_fts, 1, '«', '»', ' … ', 40) FROM provision_fts "
           "JOIN provision p ON p.rowid = provision_fts.rowid JOIN law l ON l.pageid = p.pageid "
           "WHERE provision_fts MATCH ?")
    args = [q]
    if law:
        pid, _ = resolve(law)
        sql += " AND p.pageid = ?"
        args.append(pid)
    sql += " ORDER BY bm25(provision_fts, 3.0, 1.0) + (l.cited_by > 50) * -2 LIMIT ?"
    args.append(limit)
    try:
        rows = db().execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        return f"Bad query ({e}). The FTS5 query was: {q}"
    if not rows:
        return "No provisions match. Try fewer words, synonyms, or the root form of a word."
    return "\n\n".join(f"[{pid}] {t} — {a or 'פתיח'}{' (' + h + ')' if h else ''}\n{s}"
                       for pid, t, a, n, h, s in rows)


@mcp.tool()
def get_law(law: str) -> str:
    """A law's outline: metadata, its divisions (parts, chapters, schedules) and every section with its
    heading, plus counts of its relationships. Read sections with get_sections."""
    pid, title = resolve(law)
    k, y, rev, ts, n, defs, cites, cited_by = db().execute(
        "SELECT kind, year, revid, timestamp, provisions, definitions, cites, cited_by FROM law WHERE pageid=?",
        (pid,)).fetchone()
    lines = [f"[{pid}] {title}", f"kind {k}, year {y}, {n} provisions, {defs} defined terms; "
             f"cites {cites} laws, cited by {cited_by}. Wikisource revision {rev} of {ts[:10]}.", ""]
    for kind, anchor, number, heading, amend in db().execute(
            "SELECT kind, anchor, number, heading, amendment FROM provision WHERE pageid=? AND kind IN "
            "('division','clause','signatures') ORDER BY ordinal", (pid,)):
        if kind == "division":
            lines.append(f"## {number + ' – ' if number else ''}{heading}  [{anchor}]")
        elif kind == "clause" and anchor.startswith("סעיף"):
            lines.append(f"  {number}. {heading}")
    return "\n".join(lines)


@mcp.tool()
def get_sections(law: str, sections: list[str], include_refs: bool = True) -> str:
    """Full text of the given sections of a law, e.g. sections=["1", "5א", "תוספת ראשונה"].
    Pass ["*"] for the whole law (long laws are cut at 60,000 characters; then ask for sections).
    With include_refs, each section lists the sections of other laws it cites."""
    pid, title = resolve(law)
    rows = db().execute("SELECT ordinal, kind, anchor, number, heading, amendment, text FROM provision "
                        "WHERE pageid=? ORDER BY ordinal", (pid,)).fetchall()
    want = None if sections == ["*"] else {anchor_of(s) for s in sections}
    out, cur, budget = [f"[{pid}] {title}"], None, 60000
    for o, kind, anchor, number, heading, amend, text in rows:
        if anchor:
            cur = anchor if kind != "row" else cur
        if want is not None and cur not in want and anchor not in want:
            continue
        block = f"\n{number + '. ' if number else ''}{heading}{' [' + amend + ']' if amend else ''}\n{text}".rstrip()
        if include_refs and anchor and kind == "clause":
            refs = db().execute("SELECT to_pageid, to_title, to_anchor FROM ref WHERE from_pageid=? AND from_site=?",
                                (pid, anchor)).fetchall()
            if refs:
                block += "\n  → cites: " + "; ".join(
                    f"{t}{' ' + a if a else ''}" + (f" [{d}]" if d else " (not in corpus)") for d, t, a in refs)
        budget -= len(block)
        if budget < 0:
            out.append(f"\n… cut here; ask for specific sections (from {anchor or number}).")
            break
        out.append(block)
    if len(out) == 1:
        return f"No such sections in {title}. Use get_law for its outline."
    return "\n".join(out)


@mcp.tool()
def citations(law: str, section: str = "", direction: str = "both", limit: int = 60) -> str:
    """References between laws. direction: 'out' (what this law/section cites), 'in' (which laws and
    sections cite it), or 'both'. Without section, summarizes by law with reference counts."""
    pid, title = resolve(law)
    a = anchor_of(section) if section else ""
    out = [f"[{pid}] {title}{' — ' + a if a else ''}"]
    if direction in ("out", "both"):
        if a:
            rows = db().execute("SELECT to_pageid, to_title, to_anchor FROM ref WHERE from_pageid=? AND from_site=?",
                                (pid, a)).fetchall()
            out.append(f"\nCites ({len(rows)}):")
            out += [f"- {t}{' ' + x if x else ''}" + (f" [{d}]" if d else " (not in corpus)") for d, t, x in rows[:limit]]
        else:
            rows = db().execute("SELECT to_pageid, to_title, COUNT(*), GROUP_CONCAT(DISTINCT from_site) FROM ref "
                                "WHERE from_pageid=? AND (to_pageid IS NULL OR to_pageid<>?) GROUP BY to_title "
                                "ORDER BY 3 DESC", (pid, pid)).fetchall()
            out.append(f"\nCites {len(rows)} laws:")
            out += [f"- [{d or '—'}] {t}: {n} refs, from {s[:150]}" for d, t, n, s in rows[:limit]]
    if direction in ("in", "both"):
        if a:
            rows = db().execute("SELECT r.from_pageid, l.title, r.from_site FROM ref r JOIN law l ON l.pageid=r.from_pageid "
                                "WHERE r.to_pageid=? AND r.to_anchor=? AND r.from_pageid<>? ORDER BY l.cited_by DESC",
                                (pid, a, pid)).fetchall()
            out.append(f"\nCited by ({len(rows)}):")
            out += [f"- [{f}] {t} — {s}" for f, t, s in rows[:limit]]
        else:
            rows = db().execute("SELECT r.from_pageid, l.title, COUNT(*), GROUP_CONCAT(DISTINCT r.to_anchor) FROM ref r "
                                "JOIN law l ON l.pageid=r.from_pageid WHERE r.to_pageid=? AND r.from_pageid<>? "
                                "GROUP BY r.from_pageid ORDER BY 3 DESC", (pid, pid)).fetchall()
            out.append(f"\nCited by {len(rows)} laws:")
            out += [f"- [{f}] {t}: {n} refs" + (f", to {s[:150]}" if s else "") for f, t, n, s in rows[:limit]]
    return "\n".join(out)


def definition_line(pid, site, term):
    text = " ".join(r[0] for r in db().execute(
        "SELECT text FROM provision WHERE pageid=? AND (anchor=? OR ordinal > (SELECT MIN(ordinal) FROM provision "
        "WHERE pageid=? AND anchor=?)) ORDER BY ordinal LIMIT 3", (pid, site, pid, site)))
    lines = [ln.strip() for ln in text.split("\n")]
    for test in (lambda ln: ln.startswith(f"”{term}“") or ln.startswith(f'"{term}"'),
                 lambda ln: f"”{term}“" in ln, lambda ln: re.search(r"\((?:להלן|בחוק זה)\s*[–-]\s*" + re.escape(term), ln),
                 lambda ln: term in ln):
        for i, ln in enumerate(lines):
            if test(ln):
                if ln.endswith(("–", "-", ":")):  # the definition is the list that follows
                    ln = "\n  ".join(lines[i:i + 10])
                return ln[:1200]
    return ""


@mcp.tool()
def define(term: str, law: str = "", limit: int = 25) -> str:
    """Where a term is defined ("”term“ – ..." or "(להלן – term)"), with the definition text, and which
    laws borrow that definition ("כהגדרתו ב..."). Optionally only in one law."""
    key = match_key(term)
    sql = ("SELECT d.pageid, l.title, d.term, d.site FROM definition d JOIN law l ON l.pageid=d.pageid "
           "WHERE d.key=?")
    args = [key]
    if law:
        pid, _ = resolve(law)
        sql += " AND d.pageid=?"
        args.append(pid)
    rows = db().execute(sql + " ORDER BY l.cited_by DESC LIMIT ?", args + [limit]).fetchall()
    total = db().execute("SELECT COUNT(DISTINCT pageid) FROM definition WHERE key=?", (key,)).fetchone()[0]
    if not rows:
        return f"No law defines {term!r}. Try search_text for how it is used."
    out = [f"{term!r} is defined in {total} laws" + (f" (showing {len(rows)})" if total > len(rows) else "") + ":"]
    for pid, t, tm, site in rows:
        out.append(f"\n[{pid}] {t} — {site}\n  {definition_line(pid, site, tm)}")
    lenders = db().execute("SELECT b.to_pageid, l.title, COUNT(*) FROM borrow b JOIN law l ON l.pageid=b.to_pageid "
                           "WHERE b.term=? GROUP BY b.to_pageid ORDER BY 3 DESC LIMIT 10", (key,)).fetchall()
    if lenders:
        out.append("\nBorrowed (\"כהגדרתו ב...\") from: " + "; ".join(f"{t} [{p}] ×{n}" for p, t, n in lenders))
    return "\n".join(out)


@mcp.tool()
def related_laws(law: str, limit: int = 20) -> str:
    """Laws most tied to this one: direct references both ways, borrowed definitions, and co-citation
    (laws that the same third laws cite together with this one)."""
    pid, title = resolve(law)
    score = {}

    def add(rows, w, why):
        for other, n in rows:
            if other and other != pid:
                s = score.setdefault(other, [0, []])
                s[0] += w * n
                s[1].append(f"{why} {n}")
    add(db().execute("SELECT to_pageid, COUNT(*) FROM ref WHERE from_pageid=? GROUP BY to_pageid", (pid,)), 1, "cites")
    add(db().execute("SELECT from_pageid, COUNT(*) FROM ref WHERE to_pageid=? GROUP BY from_pageid", (pid,)), 1, "cited-by")
    add(db().execute("SELECT to_pageid, COUNT(*) FROM borrow WHERE from_pageid=? GROUP BY to_pageid", (pid,)), 2, "borrows")
    add(db().execute("SELECT from_pageid, COUNT(*) FROM borrow WHERE to_pageid=? GROUP BY from_pageid", (pid,)), 2, "lends")
    # co-citation, cosine-normalized so that laws everyone cites (the Penal Law) do not dominate
    mine = db().execute("SELECT COUNT(DISTINCT from_pageid) FROM ref WHERE to_pageid=?", (pid,)).fetchone()[0] or 1
    for other, n, theirs in db().execute("""SELECT b.to_pageid, COUNT(DISTINCT a.from_pageid), l.cited_by FROM
          (SELECT DISTINCT from_pageid FROM ref WHERE to_pageid=?) a
          JOIN (SELECT DISTINCT from_pageid, to_pageid FROM ref) b ON b.from_pageid=a.from_pageid
          JOIN law l ON l.pageid=b.to_pageid GROUP BY b.to_pageid""", (pid,)):
        if other != pid and n >= 2:
            s = score.setdefault(other, [0, []])
            s[0] += 40 * n / (mine * max(theirs, 1)) ** 0.5
            s[1].append(f"co-cited {n}")
    top = sorted(score.items(), key=lambda kv: -kv[1][0])[:limit]
    return f"[{pid}] {title}\n" + "\n".join(f"- [{o}] {title_of(o)} — {', '.join(w)}" for o, (s, w) in top)


if __name__ == "__main__":
    mcp.run("stdio")
