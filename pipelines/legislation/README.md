# Legislation database: tazkirim.gov.il + the Ministerial Committee for Legislation

Since February 2025, in one place: government bill memoranda (תזכירי חוק) and draft secondary legislation from
tazkirim.gov.il, and every bill on the agendas of ועדת השרים לענייני חקיקה with its submitter and, where gov.il
published one, the committee's decision; and, for bills linked to the Knesset, their Knesset status, documents
and plenum votes.

Shown at madadim.net/legislation (page: `legislation/index.html`, behind the shared password prompt).

    python build_db.py                                   # rebuild from cache/
    python build_db.py --refresh                         # also fetch new agendas, decisions and memoranda
    python build_db.py --refresh --upload --site ../../legislation/legislation_data.json   # what refresh_all.py runs weekly

Needs `pymupdf openpyxl requests playwright python-dotenv`, a lobbybot checkout in some folder above this one or in
`LOBBYBOT_DIR` (gov.il and tazkirim fetchers) and, for scanned agendas, Tesseract plus `conflicts_of_interest/tessdata`.
It only reads public sites and emails nothing. A run that finds clearly fewer rows than the last one stops without
writing, so a source that answers partially cannot shrink the site.

## Output
Not in git; made locally:
- `legislation.xlsx`, four sheets: combined database (one row per bill); agenda items (one row per bill per meeting);
  decisions with no agenda item on that date; secondary legislation.
- `legislation_combined.csv`, `legislation.csv` (agenda items), `secondary_legislation.csv`.
- `legislation.sqlite`: normalised tables, plus the views `combined` and `results`. Source of the site file.
  Knesset tables: `knesset` (one row per linked bill: status, booklet, merged-into, how it was linked), `knesset_docs`,
  `plenum_votes` (with for/against/abstain counts) and `plenum_vote_mks`.
- Site files (in git): `legislation/legislation_data.json` and `legislation/legislation_data_votes.json` (how each MK
  voted; the page loads it only when someone opens a vote).

## The chat box (live since 2026-12-25)

"✦ שאלו את מאגר החקיקה" on the page posts to the Lambda Function URL `madadim-legislation-chat`
(eu-central-1), code `chat/app.py` + `legtools.py`. Built like the /laws chat (`pipelines/laws/chat/`) and
**sharing its budget**: the same API key (`pipelines/laws/.env`, Console workspace madadim-laws, $50/month for
both chats), the same S3 bucket (object `legislation.sqlite`) and the same DynamoDB table (keys `leg#...`).
claude-sonnet-5-5, effort high, up to 16 model calls and 3 web searches per question, server-side refusal fallback.
Tools (`legtools.py`): search_bills, get_bill, committee_meeting, vote_details, mk_votes, search_regulations, and
run_sql (one read-only SELECT: read-only connection, an authorizer that allows only reads, 8 s limit, 500 rows).
Answers link bills as `#id=<site id>` (table `site_ids`), which the page opens in the bill drawer.

Guards: 30 questions per IP per day, **$2/day for this chat** (env `MAX_PER_IP`, `MAX_DAY_USD`), reserved
concurrency 3, 12 messages per conversation, 2,000 characters per question. The database in S3 is replaced by
the weekly refresh (`--upload`); a warm Lambda checks for a new copy hourly.

Measured 2026-12-25 (5 test questions: the 27.12 agenda, drafts per ministry, a bill's history, a plenum vote,
transport regulations): $0.039-0.052 each, $0.24 in all, 12-20 s, 2-4 tool steps; answers correct and linked.
Deploy or update: `bash chat/deploy.sh` (`--db` also uploads the database). Spend today:
`aws dynamodb get-item --region eu-central-1 --table-name madadim-laws-chat-usage --key '{"pk":{"S":"leg#day#YYYY-MM-DD"}}'`.

## Sources and matching
- Agendas: gov.il PMO publications feed. Decisions: gov.il policies feed, matched by bill number (פ/) or, for
  government drafts, by title. Sponsors of private bills: Knesset OData initiators, plus the lead sponsor named on the
  agenda or decision when the Knesset list omits them (it does for some lead sponsors).
- Memorandum to committee draft (`tazkirim.py`): automatic when the title, amendment number and dates agree and only one
  memorandum fits. Others were decided by reading and are in `memo_links.json` (`memo: null` = read, no match). `tazkirim.link` says which.
- On the agenda sheet a decision counts only if its committee date equals the meeting date. The combined view shows the
  latest decision on the bill, whatever its date.
- Knesset (`knesset.py`, OData **V4**, which has plenum votes): private bills by their פ/ number; items citing a
  booklet ("ה"ח הממשלה/הכנסת מס' N") by that number plus an agreeing title, since one booklet holds several bills;
  government drafts by title only when one Knesset government bill fits: same law and subtitle, same amendment number
  if both give one, Hebrew year equal or one later, no other draft claiming it, and for a bare "(תיקון)" title only if
  the law had a single government bill in the 25th-26th Knesset. Nothing is checked by hand; doubtful drafts stay
  unlinked (2026-12-25: 33 of the 138 committee drafts linked by title, 10 items by booklet number, all 715 private bills).
- The gazette reference (ה"ח = government bill, ס"ח = enacted law, ק"ת = regulations) is as given by tazkirim.gov.il.

## Caveats
- **No decision found does not mean opposed.** Most agenda items have no published decision.
- Memoranda published before February 2025 are not included, so early-2025 government drafts often show none.
- Private bills appear only if they reached the committee's agenda or decisions; this is not every bill in the Knesset.
- Secondary legislation is not linked to the committee, nor to the Knesset's secondary-legislation table (not done:
  title matching too uncertain).
- A government draft with no Knesset link may still have been tabled: the automatic rules leave out ambiguous ones.
- Votes by show of hands have no breakdown. "נוכח" = present, did not vote. The Knesset bill-page links
  (main.knesset.gov.il LawBill.aspx) could not be opened from this machine to check; they use the long-standing format.
- `cache/knesset_vote_results.json` keeps the MK results of every vote already read (published votes do not change);
  deleting it makes the next run read them all again (a few minutes).
- 13 agendas are scans, read by eye into `scanned_agendas.json`. A new scan falls back to OCR and is reported in
  `cache/problems.txt` as `SCAN NOT TRANSCRIBED`.
- After each refresh look at the `REVIEW` lines in the log (all notes: `cache/problems.txt`), above all `MEMO LINK TO CHECK`, `PRIVATE BILL NOT IN KNESSET DATA` and
  `SCAN SPONSOR DIFFERS`.

## Files
- `build_db.py`: reads agendas and decisions, matches them to Knesset bills, builds the database, exports and site file.
- `tazkirim.py`: reads tazkirim.gov.il and matches memoranda to committee drafts.
- `knesset.py`: links bills to the Knesset and reads their status, documents and plenum votes.
- `legtools.py`, `chat/app.py`, `chat/deploy.sh`: the site chat (see above).
- `scanned_agendas.json`: bill numbers, titles and lead sponsors of the 13 scanned agendas, read by eye.
- `memo_links.json`: memorandum matches decided by reading.
- `cache/` (not in git): downloads, OCR and `problems.txt`. Safe to delete; the next run downloads it all again.

## What was done (2026-12-24)
1. Pilot on the 3 latest agendas, then all 66 agenda files since February 2025 (1,259 items, 440 published decisions).
2. Scans: OCR misread too many bill numbers, so the 13 scanned agendas were transcribed from the page images.
3. Check of the 53 text agendas: every bill number in the PDF text was compared with the database. It found one missing
   bill (פ/6761, two bills under one item), now included.
4. Sponsors: the Knesset data omits some lead sponsors (e.g. פ/5451, פ/4953). They are now added from the agenda or decision.
5. tazkirim.gov.il added: 188 memoranda and 939 draft regulations. 98 memoranda were linked to a committee bill, 65
   automatically (all read through) and 33 by reading. Two are judgement calls, noted in `memo_links.json`: the July 2025
   economic aid plan and the June 2025 land tax amendment.
6. The site's paging repeats some items and drops others, so `tazkirim.fetch` re-reads months that come out short.
7. Page built at `/legislation/`, weekly job added to `refresh_all.py`, pipeline moved here from
   `MyPythonScripts/legislation_committee`.

## What was done (2026-12-25)
1. Agenda of 27.12.2026 added. Fix: drafts two Hebrew years apart are no longer merged (the 2026 land-tax draft had
   taken the June 2025 draft's decision and memorandum). Transport ordinance draft linked to memorandum no. 141.
2. Knesset status, documents, plenum votes and per-MK votes added (`knesset.py`), shown on the page as a column, a
   filter and a section in each bill's panel, and in the xlsx.

3. Chat box added (see "The chat box").

## Open points
- חק/2102 (13.7.2025, the government reversing its withdrawal of a bill) is marked "אחר - לבדיקה" and needs a person's reading.
- Memoranda from before February 2025 could be added to fill in early-2025 government drafts.
- The tazkirim email alert in the lobbybot repo is separate from this and is still paused.
