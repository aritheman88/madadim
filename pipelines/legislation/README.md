# Legislation database: tazkirim.gov.il + the Ministerial Committee for Legislation

Since February 2025, in one place: government bill memoranda (תזכירי חוק) and draft secondary legislation from
tazkirim.gov.il, and every bill on the agendas of ועדת השרים לענייני חקיקה with its submitter and, where gov.il
published one, the committee's decision.

Shown at madadim.net/legislation (page: `legislation/index.html`, behind the shared password prompt).

    python build_db.py                                   # rebuild from cache/
    python build_db.py --refresh                         # also fetch new agendas, decisions and memoranda
    python build_db.py --refresh --site ../../legislation/legislation_data.json   # what refresh_all.py runs weekly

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

## Sources and matching
- Agendas: gov.il PMO publications feed. Decisions: gov.il policies feed, matched by bill number (פ/) or, for
  government drafts, by title. Sponsors of private bills: Knesset OData initiators, plus the lead sponsor named on the
  agenda or decision when the Knesset list omits them (it does for some lead sponsors).
- Memorandum to committee draft (`tazkirim.py`): automatic when the title, amendment number and dates agree and only one
  memorandum fits. Others were decided by reading and are in `memo_links.json` (`memo: null` = read, no match). `tazkirim.link` says which.
- On the agenda sheet a decision counts only if its committee date equals the meeting date. The combined view shows the
  latest decision on the bill, whatever its date.
- The gazette reference (ה"ח = government bill, ס"ח = enacted law, ק"ת = regulations) is as given by tazkirim.gov.il.

## Caveats
- **No decision found does not mean opposed.** Most agenda items have no published decision.
- Memoranda published before February 2025 are not included, so early-2025 government drafts often show none.
- Private bills appear only if they reached the committee's agenda or decisions; this is not every bill in the Knesset.
- Secondary legislation is not linked to the committee.
- 13 agendas are scans, read by eye into `scanned_agendas.json`. A new scan falls back to OCR and is reported in
  `cache/problems.txt` as `SCAN NOT TRANSCRIBED`.
- After each refresh look at the `REVIEW` lines in the log (all notes: `cache/problems.txt`), above all `MEMO LINK TO CHECK`, `PRIVATE BILL NOT IN KNESSET DATA` and
  `SCAN SPONSOR DIFFERS`.

## Files
- `build_db.py`: reads agendas and decisions, matches them to Knesset bills, builds the database, exports and site file.
- `tazkirim.py`: reads tazkirim.gov.il and matches memoranda to committee drafts.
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

## Open points
- חק/2102 (13.7.2025, the government reversing its withdrawal of a bill) is marked "אחר - לבדיקה" and needs a person's reading.
- Memoranda from before February 2025 could be added to fill in early-2025 government drafts.
- The tazkirim email alert in the lobbybot repo is separate from this and is still paused.
