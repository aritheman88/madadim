# laws — Israeli law corpus (madadim.net/laws + an MCP research server)

Every law, ordinance, regulation and order in Hebrew Wikisource's **Open Law Book** (ספר החוקים הפתוח):
6,204 documents, 196,119 provisions, 73,129 defined terms, 123,617 references between laws
(dump of 2026-12-01). Started 2026-12-12.

## Where it comes from

Same source and parser as Pavel Kaminsky's
[lean-israeli-law](https://github.com/kaminskypavel/lean-israeli-law): the monthly Hebrew Wikisource
XML dump, every main-namespace page containing `{{ח:התחלה}}`. `vendor/` holds his `wikitext.py`,
`generate.py` and `export_db.py` **unchanged** (Apache-2.0, `vendor/LICENSE`, commit in
`vendor/UPSTREAM_COMMIT`). We call his `generate.analyze()` and skip the Lean output. Our counts match
his README exactly; that's the check that the vendored parser runs right here.

The text is CC BY-SA 4.0, credited to Wikisource contributors (the page footer says so). It is
**not the official text** (Reshumot is) and can lag recent amendments: each law carries its
Wikisource revision date.

## Build

```sh
# 1. dump (~470 MB; new one monthly at https://dumps.wikimedia.org/hewikisource/)
curl -L -o C:/Users/Ariel/lawsdata/dump/hewikisource-YYYYMMDD-pages-articles.xml.bz2 \
  https://dumps.wikimedia.org/hewikisource/YYYYMMDD/hewikisource-YYYYMMDD-pages-articles.xml.bz2
# 2. extract (4 min) -> db (2 min) -> web (1 min)
PYTHONUTF8=1 python build.py all C:/Users/Ariel/lawsdata/dump/hewikisource-YYYYMMDD-pages-articles.xml.bz2
```

`PYTHONUTF8=1` matters on Windows: the vendored code opens files without an encoding.

Outputs:
- `data/laws.db` (gitignored, ~250 MB): tables `law`, `provision` (+ FTS5 `provision_fts`),
  `definition`, `ref` (section → other law/section), `internal_ref`, `borrow` ("כהגדרתו ב..."),
  `publication` (Reshumot links), `meta`.
- `../../laws/data/` (committed, ~150 MB): `index.json` (all titles + counts) and `law/<pageid>.json`
  (provisions, definitions, references in and out per section, publications). The page
  `laws/index.html` reads only these.

## The site page (madadim.net/laws)

Static, same gate/disclaimer as the other pages. Title search with type filter and sort; each law
renders in full with its table of contents. Under every section are chips for the sections of
other laws it cites (←), the laws that cite it (→), and borrowed definitions. The side panel lists
cited/citing laws, laws that borrow its definitions, its defined terms and Reshumot publications.
The search bar has two modes: law names (in the browser) and **full text** ("בכל הטקסט"), which
finds any string of 2+ characters anywhere in the corpus. It's an exact substring match after
`textnorm.norm` (niqqud, gershayim/quote and maqaf/dash variants ignored). Results are grouped by law
with snippets; a click opens the law at that section with every occurrence marked.

## Full-text search backend (live since 2026-12-13)

`build.py search` writes `data/laws_search.db` (190 MB, 36 s): every provision's heading + text,
normalized, in an FTS5 **trigram** index (`detail=none`), plus a `prov` table (pageid, position,
anchor, number). Lambda `madadim-laws-search` (`chat/search_app.py` + `textnorm.py`, no
dependencies, eu-central-1) copies it from the chat's S3 bucket to `/tmp` on a cold start (~3 s)
and answers in 5-50 ms for 3+ characters. 1-2 characters can't use the index; they're a scan
(`instr`, ~0.6 s; the Lambda runtime's older SQLite returns nothing for short trigram LIKEs). No
Claude, so no API cost. Guards: 1,500 searches per IP per day (counter `s#ip#...` in the chat's
DynamoDB table) and reserved concurrency 10. At most 5,000 matching sections per query; snippets
for the 150 laws with the most hits.

Deploy: `bash chat/deploy_search.sh` (`--db` after `build.py search`). The page's `SEARCH_URL` is
the function URL it prints.

## The network page (madadim.net/laws/network)

`python network.py` (1 min, reads `data/laws.db`) writes `../../laws/network/data.json` (1.4 MB):
6,152 laws that cite or are cited by another law, 39,779 directed law-to-law links, 34 Louvain
communities named after their two most-cited laws. Node area = number of laws citing it; color =
primary / secondary / other legislation. Layout is two-level (`grouped_layout`): communities placed
by a force layout of the community graph, then each community's own layout inside its circle. A
single ForceAtlas2 run (plain or LinLog) drew one undifferentiated ball, so it was dropped. Rerun
after every `build.py db`.

## The research agent (MCP server)

`server.py` exposes the DB to Claude as tools: `find_law`, `search_text` (FTS5, expands Hebrew
prefixes ו/ה/ב/ל/מ/ש/כ), `get_law` (outline), `get_sections`, `citations` (in/out, law or section),
`define` (where a term is defined + who borrows it), `related_laws` (references, borrowed
definitions, cosine-normalized co-citation). Local and read-only, with no API cost beyond the Claude
subscription. The tools themselves are in `lawtools.py`, shared with the chat box.

```sh
python -m venv .venv && .venv/Scripts/python -m pip install "mcp>=2"   # mcp 2.x: MCPServer, not FastMCP
claude mcp add israeli-law -- C:/Users/Ariel/PycharmProjects/MyPythonScripts/cbs/pipelines/laws/.venv/Scripts/python.exe C:/Users/Ariel/PycharmProjects/MyPythonScripts/cbs/pipelines/laws/server.py
```

## The chat box (live since 2026-12-12)

The "✦ שאלו את ספר החוקים" panel on the page posts to an AWS Lambda Function URL in **eu-central-1**
(il-central-1 has no Function URLs): `madadim-laws-chat`, code `chat/app.py` + `lawtools.py`.
It runs the same 7 tools plus Anthropic's web search (`web_search_20260318`, max 4 per question) on
**claude-sonnet-5-5** (effort high, up to 20 model calls, prompt caching, server-side refusal
fallback). The prompt has it answer from its own knowledge first, then confirm every law and section
in the corpus, mark what it couldn't confirm "(לא אומת בנוסח החוק)", and put web findings in a
separate "עדכונים מהרשת" section with links. `laws.db` sits in the private bucket `madadim-laws-data-<acct>-eu-central-1` and is
copied to `/tmp` on a cold start (~20 s first answer, then ~10-25 s).

Shared since 2026-12-25 with the madadim.net/legislation chat (`pipelines/legislation/chat/`): it uses this
key and workspace, this bucket (object `legislation.sqlite`) and this usage table (keys `leg#...`, its own $2/day).

Money guards, outermost first:
- Claude Console: workspace **madadim-laws** has a **$50/month** limit (the Lobby 99 org's $70 cap
  also applies). The Lambda's key belongs to that workspace and is read from `pipelines/laws/.env`
  (gitignored) by the deploy script.
- DynamoDB `madadim-laws-chat-usage`: 30 questions per IP per day (IPs stored only as salted hashes,
  TTL 3 days) and $3/day site-wide (env `MAX_PER_IP`, `MAX_DAY_USD` on the function).
- Reserved concurrency 3; 12 messages per conversation; 2,000 characters per question; 20 model calls
  and 4 web searches per question. The browser sends only question/answer text, never tool results.

Measured: ~$0.02-0.04 per simple question; a broad one (the household-appliance import question)
took 87 s, 55 tool steps and **$0.51**, so the $50 month is ~100 broad questions and the $3/day cap
~6. Levers if that's too much: fewer steps (12-14), fewer searches, or effort medium. Deploy or update: `bash chat/deploy.sh` (add `--db` after a
rebuild of laws.db). Spend today: `aws dynamodb get-item --region eu-central-1 --table-name
madadim-laws-chat-usage --key '{"pk":{"S":"day#YYYY-MM-DD"}}'`. `chat_cost_test.py` reruns the cost test.

## Ideas not done yet

- Stream the answer (Python Lambda URLs can't stream; would need Node or a web adapter).
- Corpus-wide analyses: definitions of the same term that disagree across laws, sections citing
  repealed/missing laws (617 references point outside the corpus), most-amended laws, regulator powers.
- Monthly refresh task once the format is settled.
