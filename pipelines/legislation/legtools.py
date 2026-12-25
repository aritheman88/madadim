"""Research tools over legislation.sqlite, for the chat on madadim.net/legislation (chat/app.py).

Every tool returns plain text. Bills are shown with their site id in square brackets, e.g. [p25-5631];
the chat links them as [title](#id=p25-5631). Draft regulations: [reg:<id>] -> (#tab=regs&id=<id>).
"""
import os
import re
import sqlite3
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("LEGISLATION_DB", os.path.join(HERE, "legislation.sqlite"))
TOOL_NAMES = ["search_bills", "get_bill", "committee_meeting", "vote_details", "mk_votes", "search_regulations", "run_sql"]
MEMO, SECONDARY = 'חקיקה ראשית', 'חקיקת משנה'
NO_DECISION = 'לא נמצאה החלטה שפורסמה'

_db = None


def db():
    global _db
    if _db is None:
        _db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, check_same_thread=False)
        _db.row_factory = sqlite3.Row
        _db.create_function("fold", 1, fold, deterministic=True)
    return _db


def reset():
    """Drop the connection (the file was replaced by a newer build)."""
    global _db
    if _db is not None:
        _db.close()
        _db = None


def fold(s):
    """For matching: no quotes, punctuation or extra spaces; final letters as regular ones."""
    s = str(s or '').replace('״', '"').replace('׳', "'")
    s = re.sub(r'["\'.,()\[\]\-–_/\\:]', ' ', s)
    s = s.translate(str.maketrans('ךםןףץ', 'כמנפצ'))
    return ' ' + re.sub(r'\s+', ' ', s).strip().lower() + ' '


def terms_of(query):
    return [t for t in fold(query).split() if t]


def cut(s, n):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n].rstrip() + '…'


BILL_ROW = """SELECT s.site_id, c.*, k.status k_status, k.name k_name, k.series k_series, k.url k_url
  FROM combined c JOIN site_ids s USING(bill_id) LEFT JOIN knesset k USING(bill_id)"""


def line(r):
    dec = r['decision'] and f"{r['decision']}{' (בתנאים)' if r['conditional'] else ''} {r['decision_date']}"
    parts = [f"[{r['site_id']}] {r['title']}", r['kind'], r['submitted_by'] and cut(r['submitted_by'], 80),
             r['p_number'] and f"פ/{r['p_number']}/{r['knesset_num']}",
             r['memo_published'] and f"תזכיר {r['memo_published']}",
             r['meetings'] and f"ועדת שרים: {r['meetings']} ישיבות, אחרונה {r['last_meeting']}",
             dec and f"החלטה אחרונה: {dec}" or (r['meetings'] and f"החלטה: {NO_DECISION}"),
             r['k_status'] and f"בכנסת: {r['k_status']}"]
    return ' | '.join(p for p in parts if p)


def search_bills(query: str = "", kind: str = "", decision: str = "", knesset_status: str = "", submitted_by: str = "",
                 date_from: str = "", date_to: str = "", limit: int = 25) -> str:
    """Find bills and memoranda: government drafts, private bills, and memoranda from tazkirim.gov.il.
    query: words that must all appear in the title, memorandum title, Knesset name, submitter, topics or
    memorandum summary (any order; Hebrew prefixes are not stripped, so try the bare word too).
    kind: ממשלתית / פרטית / אחר. decision: words of the committee's latest decision, e.g. התנגדות, תמיכה, אישור,
    or "none" for bills discussed with no published decision. knesset_status: words of the Knesset status, e.g.
    "קריאה שלישית", "נעצרה", or "none" for bills not found in the Knesset data. submitted_by: minister, ministry
    or MK. date_from/date_to (YYYY-MM-DD): any activity (memorandum, meeting or decision) in that range.
    Returns one line per bill, newest activity first: [site id] title | kind | submitter | ... ."""
    sql, args = [BILL_ROW, "WHERE 1"], []
    for t in terms_of(query):
        sql.append("AND fold(c.title||' '||COALESCE(c.memo_title,'')||' '||COALESCE(k.name,'')||' '||COALESCE(c.submitted_by,'')"
                   "||' '||COALESCE(c.topics,'')||' '||COALESCE(c.summary,'')) LIKE ?")
        args.append(f"%{t}%")
    if kind:
        sql.append("AND c.kind LIKE ?")
        args.append(f"{kind.strip()}%")
    if decision == "none":
        sql.append("AND c.decision IS NULL AND c.meetings > 0")
    elif decision:
        sql.append("AND c.decision LIKE ?")
        args.append(f"%{decision.strip()}%")
    if knesset_status == "none":
        sql.append("AND k.bill_id IS NULL")
    elif knesset_status:
        sql.append("AND k.status LIKE ?")
        args.append(f"%{knesset_status.strip()}%")
    if submitted_by:
        for t in terms_of(submitted_by):
            sql.append("AND fold(c.submitted_by) LIKE ?")
            args.append(f"%{t}%")
    if date_from or date_to:
        a, b = date_from or "0000", (date_to or "9999") + "~"
        sql.append("""AND (c.memo_published BETWEEN ? AND ? OR EXISTS (SELECT 1 FROM agenda_items x JOIN meetings m USING(page)
                      WHERE x.bill_id=c.bill_id AND m.meeting_date BETWEEN ? AND ?)
                      OR EXISTS (SELECT 1 FROM decisions d WHERE d.bill_id=c.bill_id AND d.committee_date BETWEEN ? AND ?))""")
        args += [a, b] * 3
    rows = db().execute(' '.join(sql), args).fetchall()
    limit = max(1, min(int(limit or 25), 80))
    if not rows:
        return "No bills match. Try fewer or shorter words."
    out = [f"{len(rows)} bills match" + (f"; first {limit}:" if len(rows) > limit else ":")]
    return '\n'.join(out + [line(r) for r in rows[:limit]])


def find_bill(bill):
    """A bill by site id, פ/ number (e.g. 5631 or פ/5631/25), or words of its title."""
    b = str(bill).strip().strip('[]')
    r = db().execute("SELECT bill_id FROM site_ids WHERE site_id=?", (b,)).fetchone()
    if r:
        return r[0]
    m = re.fullmatch(r"(?:פ\s*/\s*)?(\d{2,5})(?:\s*/\s*(\d{2}))?", b)
    if m:
        rows = db().execute("SELECT bill_id FROM bills WHERE p_number=? AND (? IS NULL OR knesset_num=?) ORDER BY knesset_num DESC",
                            (int(m[1]), m[2], m[2])).fetchall()
        if rows:
            return rows[0][0]
    t = terms_of(b)
    if t:
        rows = db().execute("SELECT bill_id FROM bills WHERE " + " AND ".join(["fold(title) LIKE ?"] * len(t)),
                            [f"%{x}%" for x in t]).fetchall()
        if len(rows) == 1:
            return rows[0][0]
    return None


def get_bill(bill: str) -> str:
    """Everything known about one bill: memorandum (dates, public comments, summary), every committee agenda
    and decision with its full text, and in the Knesset: status, booklet, documents and plenum votes (with vote
    ids for vote_details). bill: the site id from search_bills (e.g. p25-5631), a פ/ number, or an exact title."""
    bid = find_bill(bill)
    if bid is None:
        return f"No single bill found for {bill!r}. Use search_bills first and pass the [site id]."
    r = db().execute(BILL_ROW + " WHERE c.bill_id=?", (bid,)).fetchone()
    if r is None:
        return f"{bill!r} is not shown on the site."
    x = db().execute
    out = [line(r)]
    if r['memo_published']:
        out.append(f"\nתזכיר: {r['memo_title']}\nפורסם {r['memo_published']}, הערות עד {r['comments_until'] or '?'}, "
                   f"{r['comments'] or 0} הערות{', הפצה מקוצרת' if r['short_notice'] else ''}. {r['memo_url'] or ''}")
        if r['gazette']:
            out.append(f"רשומות: {r['gazette']}")
        if r['summary']:
            out.append("תקציר: " + cut(r['summary'], 1500))
    names = [n for n, in x("SELECT name FROM sponsors WHERE bill_id=? ORDER BY ordinal", (bid,))]
    if names:
        out.append("\nמגישים: " + ', '.join(names))
    meet = x("""SELECT m.meeting_date, a.item, a.letter, a.discussion, a.title_as_read, m.pdf_url FROM agenda_items a JOIN meetings m USING(page)
                WHERE a.bill_id=? ORDER BY m.meeting_date""", (bid,)).fetchall()
    for m in meet:
        out.append(f"\nסדר היום של ועדת השרים {m['meeting_date']}, סעיף {m['letter'] or m['item']}"
                   f"{' (' + m['discussion'] + ')' if m['discussion'] else ''}: {m['title_as_read']}")
    for d in x("SELECT * FROM decisions WHERE bill_id=? ORDER BY committee_date", (bid,)):
        out.append(f"\nהחלטה {d['number']} ({d['committee_date']}): {d['decision']}{' בתנאים' if d['conditional'] else ''}\n"
                   f"{cut(d['text'], 2500)}\n{d['url']}")
    if meet and not x("SELECT 1 FROM decisions WHERE bill_id=?", (bid,)).fetchone():
        out.append(f"\n({NO_DECISION}. That is not opposition: gov.il publishes decisions for only some items.)")
    k = x("SELECT * FROM knesset WHERE bill_id=?", (bid,)).fetchone()
    if k:
        out.append(f"\nבכנסת: {k['status']} | {k['name']} | הכנסת ה-{k['knesset_num']} | {k['series'] or ''} | {k['url']}"
                   f"\n(linked {k['how']})")
        if k['merged_into_name']:
            out.append(f"מוזגה לתוך: {k['merged_into_name']} ({k['merged_into_status']})")
        docs = x("SELECT kind, url FROM knesset_docs WHERE knesset_bill_id=? AND kind<>'חומר רקע' ORDER BY updated", (k['knesset_bill_id'],)).fetchall()
        for d in docs:
            out.append(f"מסמך: {d['kind']} {d['url']}")
        votes = x("SELECT * FROM plenum_votes WHERE knesset_bill_id=? ORDER BY time", (k['knesset_bill_id'],)).fetchall()
        for v in votes:
            n = f"{v['yes']} בעד, {v['no']} נגד, {v['abstain']} נמנעו" if v['yes'] is not None else f"{v['method']}, ללא פירוט"
            out.append(f"הצבעה {v['vote_id']} ({v['time']}): {v['for_option']}{' - ' + v['subject'] if v['subject'] else ''}: {n}")
    else:
        out.append("\nNot linked to a Knesset bill (a government draft is linked only when the match is unambiguous).")
    return '\n'.join(out)


def committee_meeting(date: str = "", date_from: str = "", date_to: str = "") -> str:
    """The Ministerial Committee for Legislation's agendas. With date (YYYY-MM-DD): every item of that meeting,
    with the submitter and the decision made that day. With date_from/date_to, or nothing: the list of
    meetings (date, number of items, decisions published)."""
    x = db().execute
    if date:
        rows = x("""SELECT r.*, s.site_id FROM results r JOIN site_ids s USING(bill_id) WHERE r.meeting_date=? ORDER BY r.page, r.item""", (date,)).fetchall()
        if not rows:
            near = x("SELECT meeting_date FROM meetings ORDER BY ABS(julianday(meeting_date)-julianday(?)) LIMIT 3", (date,)).fetchall()
            return f"No agenda for {date}. Nearest meetings: {', '.join(n[0] for n in near)}"
        out = [f"Agenda of {date} ({rows[0]['pdf_url']}):"]
        for r in rows:
            out.append(f"{r['item']}. [{r['site_id']}] {r['title']} | {r['kind']} | {r['submitted_by'] or ''}"
                       f"{' | ' + r['discussion'] if r['discussion'] else ''} | "
                       + (f"{r['decision']}{' בתנאים' if r['conditional'] else ''} ({r['decision_number']})" if r['decision'] else NO_DECISION))
        return '\n'.join(out)
    rows = x("""SELECT m.meeting_date, COUNT(DISTINCT a.bill_id) items,
                (SELECT COUNT(*) FROM decisions d WHERE d.committee_date=m.meeting_date) decisions
                FROM meetings m LEFT JOIN agenda_items a USING(page) WHERE m.meeting_date BETWEEN ? AND ?
                GROUP BY m.meeting_date ORDER BY m.meeting_date DESC""", (date_from or "0000", date_to or "9999")).fetchall()
    return '\n'.join([f"{len(rows)} meetings:"] + [f"{r[0]}: {r[1]} items, {r[2]} decisions published" for r in rows])


def vote_details(vote_id: int) -> str:
    """How each MK voted in one plenum vote (vote ids come from get_bill or mk_votes)."""
    x = db().execute
    v = x("SELECT * FROM plenum_votes WHERE vote_id=?", (int(vote_id),)).fetchone()
    if not v:
        return f"No vote {vote_id} in the database (only votes on bills shown on the site are kept)."
    head = f"Vote {v['vote_id']} ({v['time']}): {v['title']} - {v['for_option']}{' - ' + v['subject'] if v['subject'] else ''}"
    rows = x("SELECT result, mk_name FROM plenum_vote_mks WHERE vote_id=? ORDER BY result, mk_name", (v['vote_id'],)).fetchall()
    if not rows:
        return head + f"\n{v['method']}: no breakdown by MK."
    groups = {}
    for r in rows:
        groups.setdefault(r['result'], []).append(r['mk_name'])
    return head + ''.join(f"\n{k} ({len(n)}): {', '.join(n)}" for k, n in groups.items())


def mk_votes(name: str, query: str = "", limit: int = 40) -> str:
    """How one MK voted in plenum votes on bills shown on the site. name: the MK's name or part of it.
    query: optional words of the bill title. Newest first."""
    t = terms_of(name)
    if not t:
        return "Give a name."
    x = db().execute
    who = x("SELECT DISTINCT mk_id, mk_name FROM plenum_vote_mks WHERE " + " AND ".join(["fold(mk_name) LIKE ?"] * len(t)),
            [f"%{w}%" for w in t]).fetchall()
    if not who:
        return f"No MK matching {name!r} voted in the votes kept here."
    if len(who) > 1:
        return "Several MKs match: " + ', '.join(w[1] for w in who) + ". Give the full name."
    sql = """SELECT v.vote_id, v.time, v.for_option, v.subject, r.result, k.name, s.site_id FROM plenum_vote_mks r
             JOIN plenum_votes v USING(vote_id) JOIN knesset k ON k.knesset_bill_id=v.knesset_bill_id JOIN site_ids s ON s.bill_id=k.bill_id
             WHERE r.mk_id=?"""
    args = [who[0][0]]
    for w in terms_of(query):
        sql += " AND fold(k.name) LIKE ?"
        args.append(f"%{w}%")
    rows = x(sql + " GROUP BY v.vote_id ORDER BY v.time DESC", args).fetchall()
    limit = max(1, min(int(limit or 40), 100))
    out = [f"{who[0][1]}: {len(rows)} votes" + (f"; newest {limit}:" if len(rows) > limit else ":")]
    out += [f"{r['time']} | {r['result']} | [{r['site_id']}] {r['name']} | {r['for_option']}{' - ' + r['subject'] if r['subject'] else ''} | vote {r['vote_id']}"
            for r in rows[:limit]]
    return '\n'.join(out)


def search_regulations(query: str = "", ministry: str = "", date_from: str = "", date_to: str = "", open_only: bool = False,
                       limit: int = 25) -> str:
    """Draft secondary legislation (regulations, orders, rules) published for public comment on tazkirim.gov.il
    since February 2025. Not linked to the committee or the Knesset. query: words in the title, topics or
    summary. ministry: words of the ministry. date range on the publication date. open_only: still open for
    comments today. Returns [reg:<id>] title | ministry | published | comments until | gazette."""
    sql, args = ["SELECT * FROM tazkirim WHERE doc_type=?"], [SECONDARY]
    for t in terms_of(query):
        sql.append("AND fold(title||' '||COALESCE(topics,'')||' '||COALESCE(summary,'')) LIKE ?")
        args.append(f"%{t}%")
    for t in terms_of(ministry):
        sql.append("AND fold(ministry) LIKE ?")
        args.append(f"%{t}%")
    if date_from or date_to:
        sql.append("AND published BETWEEN ? AND ?")
        args += [date_from or "0000", (date_to or "9999") + "~"]
    if open_only:
        sql.append("AND comments_until >= date('now')")
    rows = db().execute(' '.join(sql) + " ORDER BY published DESC", args).fetchall()
    limit = max(1, min(int(limit or 25), 80))
    if not rows:
        return "No draft regulations match."
    out = [f"{len(rows)} drafts match" + (f"; newest {limit}:" if len(rows) > limit else ":")]
    out += [f"[reg:{r['activity_id']}] {r['title']} | {r['ministry']} | פורסם {r['published']} | הערות עד {r['comments_until'] or '?'}"
            f"{' | ' + r['gazette'] if r['gazette'] else ''}{' | ' + cut(r['summary'], 200) if r['summary'] else ''}" for r in rows[:limit]]
    return '\n'.join(out)


SCHEMA_DOC = """Tables (SQLite, read-only):
bills(bill_id, kind ['ממשלתית'|'פרטית'|'אחר / שלב מתקדם בכנסת'], title, knesset_num, p_number, submitted_by, knesset_bill_id)
site_ids(bill_id, site_id)  -- the id to show and link, e.g. [p25-5631]
sponsors(bill_id, ordinal, name)
meetings(page, meeting_date, published, page_url, pdf_url, scanned)
agenda_items(page, item, letter, bill_id, discussion, appendix, pdf_pages, sponsor_as_printed, title_as_read)
decisions(number, committee_date, title, bill_id, decision, conditional, text, gov_decision, url)
  -- decision: תמיכה, אישור, התנגדות, הועבר להכרעת הקואליציה, אשרור, אישור דין רציפות, ללא עמדה, אחר - לבדיקה; conditional=1 means with conditions
tazkirim(activity_id, file_number, doc_type ['חקיקה ראשית'=memorandum | 'חקיקת משנה'=draft regulation], title, ministry, published,
  comments_until, comments, short_notice, short_reason, topics, summary, gazette, gazette_url, url, draft_url, bill_id, link)
knesset(bill_id, knesset_bill_id, how, name, knesset_num, status, series, published, merged_into, merged_into_name, merged_into_status, url)
knesset_docs(knesset_bill_id, kind, url, updated)
plenum_votes(vote_id, knesset_bill_id, time, title, subject, for_option, method, yes, no, abstain)
plenum_vote_mks(vote_id, mk_id, mk_name, result ['בעד'|'נגד'|'נמנע'|'נוכח'])
Views: combined (one row per bill: bill_id, kind, title, p_number, knesset_num, submitted_by, memo_published, comments_until,
  comments, short_notice, topics, first_meeting, last_meeting, meetings, decision, conditional, decision_date, decision_text,
  decisions, gazette, gazette_url, summary, memo_title, memo_url, draft_url, decision_url, agenda_url);
  results (one row per agenda item with that day's decision: meeting_date, item, kind, title, p_number, submitted_by, discussion,
  decision, conditional, decision_text, decision_number, decision_url, pdf_url, scanned, bill_id, page).
Function fold(text): normalised text for LIKE matching (use fold(col) LIKE '%word%' with a bare word).
Dates are 'YYYY-MM-DD' text."""


def _authorize(action, *args):
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def run_sql(query: str, limit: int = 200) -> str:
    """Run one read-only SELECT over the database, for counts, groupings and questions the other tools do not
    answer (e.g. decisions per ministry, share of private bills opposed, bills discussed more than once).
    Returns at most `limit` rows (max 500) as tab-separated text. Schema:
    """
    q = query.strip().rstrip(';')
    if ';' in q or not re.match(r'(?is)^\s*(with|select)\b', q):
        return "Only one SELECT (or WITH ... SELECT) statement."
    con = db()
    deadline = time.time() + 8
    con.set_authorizer(_authorize)
    con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 10000)
    try:
        cur = con.execute(q)
        limit = max(1, min(int(limit or 200), 500))
        rows = cur.fetchmany(limit + 1)
        cols = [c[0] for c in cur.description or []]
    except sqlite3.Error as e:
        return f"SQL error: {e}"
    finally:
        con.set_authorizer(None)
        con.set_progress_handler(None, 0)
    more = len(rows) > limit
    out = ['\t'.join(cols)] + ['\t'.join(cut(str(v), 300) if v is not None else '' for v in r) for r in rows[:limit]]
    return '\n'.join(out) + (f"\n(more rows; first {limit} shown)" if more else f"\n({len(rows)} rows)")


run_sql.__doc__ += SCHEMA_DOC                      # the model needs the schema in the tool description
