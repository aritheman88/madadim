"""AWS Lambda behind a Function URL: the chat box on madadim.net/legislation.

POST {"messages": [{"role": "user"|"assistant", "content": "..."}]}  (text only; last one is the user's)
-> {"answer": "...", "steps": [{"tool": ..., "input": {...}}], "sources": [...]}  or  {"error": "..."}

Modelled on the madadim.net/laws chat (pipelines/laws/chat/app.py) and sharing its Console workspace
(madadim-laws, $50/month) and its usage table, under its own keys ("leg#..."). The model researches with
the legtools.py tools over legislation.sqlite, which is copied from S3 to /tmp and re-checked hourly
(the weekly refresh uploads a new build). Guards against a public endpoint draining the API budget:
  - per IP: MAX_PER_IP questions a day; this chat: MAX_DAY_USD a day (DynamoDB counters)
  - MAX_TURNS per conversation, MAX_CHARS per message, MAX_STEPS model calls per question
  - the Console workspace's own monthly limit stops everything regardless
"""
import datetime
import hashlib
import json
import os
import time
from decimal import Decimal

import boto3

DB_PATH = "/tmp/legislation.sqlite"
os.environ.setdefault("LEGISLATION_DB", DB_PATH)
import legtools  # noqa: E402

import anthropic  # noqa: E402

MODEL = "claude-sonnet-5-5"            # same model as the /laws chat
PRICE = (2.00, 10.00, 0.10, 2.50)      # $/1M: input, output, cache read, cache write
MAX_STEPS = 16
WEB_SEARCH_USD = 0.01                  # $10 per 1,000 searches, plus the result text as input tokens
MAX_TURNS = 12                         # messages per conversation (6 questions)
MAX_CHARS = 2000
MAX_PER_IP = int(os.environ.get("MAX_PER_IP", "30"))
MAX_DAY_USD = float(os.environ.get("MAX_DAY_USD", "2"))
TABLE = os.environ.get("USAGE_TABLE", "madadim-laws-chat-usage")
PREFIX = "leg#"                        # keys of this chat in the shared table
DB_CHECK_SECONDS = 3600

SYSTEM = """You are the research assistant on madadim.net/legislation, a public site that tracks Israeli
legislation; most users write in Hebrew. Through your tools you have the site's database, built weekly from
public sources since February 2025:
- government bill memoranda (תזכירי חוק) and draft secondary legislation from tazkirim.gov.il, with public
  comment periods, number of comments and summaries;
- every bill on the agendas of the Ministerial Committee for Legislation (ועדת השרים לענייני חקיקה), its
  submitter, and the committee's published decisions with their full text;
- for bills linked to the Knesset (all private bills, and government drafts only when the match is
  unambiguous): Knesset status, documents, plenum votes and how each MK voted.

How to research:
- Use search_bills / get_bill for specific bills, committee_meeting for an agenda, vote_details and mk_votes
  for votes, search_regulations for draft regulations, and run_sql for counts, comparisons and patterns.
  Check the data rather than answering from memory; read the decision text before characterising a decision.
- Web search is for context the database lacks: news about a bill, what happened after the last data, or
  background on a law. Prefer official sources (gov.il, knesset.gov.il, main.knesset.gov.il).

What the data does not say (tell the user when it matters):
- "No published decision" does not mean the committee opposed or ignored a bill: gov.il publishes decisions
  for only some agenda items.
- A government draft not linked to the Knesset may still have been tabled.
- Memoranda before February 2025 are not included; private bills appear only if they reached the committee.

How to answer (in the language of the question):
- Lead with a short direct answer, then the details. Keep it tight; up to about 400 words for broad questions.
- Link every bill you mention with its site id in this exact markdown form: [title](#id=p25-5631), and a draft
  regulation as [title](#tab=regs&id=a13...). The id is the value in square brackets in tool output.
  Never invent an id.
- For counts and statistics say what was counted (period, which bills).
- Facts from the web go in their own labelled part ("מהרשת"), each with its source as a markdown link
  [title](https://...). Never present web material as coming from the database.
- Questions unrelated to Israeli legislation: say briefly that this assistant only researches legislation.

"""

FIELDS = {
    "search_bills": {"query": "string", "kind": "string", "decision": "string", "knesset_status": "string",
                     "submitted_by": "string", "date_from": "string", "date_to": "string", "limit": "integer"},
    "get_bill": {"bill": "string"},
    "committee_meeting": {"date": "string", "date_from": "string", "date_to": "string"},
    "vote_details": {"vote_id": "integer"},
    "mk_votes": {"name": "string", "query": "string", "limit": "integer"},
    "search_regulations": {"query": "string", "ministry": "string", "date_from": "string", "date_to": "string",
                           "open_only": "boolean", "limit": "integer"},
    "run_sql": {"query": "string", "limit": "integer"},
}
REQUIRED = {"get_bill": ["bill"], "vote_details": ["vote_id"], "mk_votes": ["name"], "run_sql": ["query"]}
TOOLS = [{"name": n, "description": getattr(legtools, n).__doc__, "input_schema": {
    "type": "object", "properties": {k: {"type": t} for k, t in f.items()}, "required": REQUIRED.get(n, [])}}
    for n, f in FIELDS.items()]
TOOLS.append({"type": "web_search_20260318", "name": "web_search", "max_uses": 3,
              "user_location": {"type": "approximate", "timezone": "Asia/Jerusalem"}})
FUNCS = {name: getattr(legtools, name) for name in legtools.TOOL_NAMES}

_client = None
_table = boto3.resource("dynamodb").Table(TABLE)
_db_state = {"etag": None, "checked": 0}


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], max_retries=2, timeout=150)
    return _client


def ensure_db():
    """Download the database on a cold start; when warm, fetch a newer build at most hourly."""
    now = time.time()
    if os.path.exists(DB_PATH) and now - _db_state["checked"] < DB_CHECK_SECONDS:
        return
    s3 = boto3.client("s3")
    bucket, key = os.environ["DB_BUCKET"], os.environ.get("DB_KEY", "legislation.sqlite")
    etag = s3.head_object(Bucket=bucket, Key=key)["ETag"]
    _db_state["checked"] = now
    if os.path.exists(DB_PATH) and etag == _db_state["etag"]:
        return
    t0 = time.time()
    s3.download_file(bucket, key, DB_PATH + ".part")
    legtools.reset()
    os.replace(DB_PATH + ".part", DB_PATH)
    _db_state["etag"] = etag
    print(f"db downloaded in {time.time() - t0:.1f}s")


def reply(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json; charset=utf-8"},
            "body": json.dumps(body, ensure_ascii=False)}


def check_limits(ip, day):
    """Count this question; refuse when the IP or this chat has used its share today."""
    ttl = int(time.time()) + 3 * 86400
    r = _table.update_item(Key={"pk": f"{PREFIX}ip#{ip}#{day}"}, UpdateExpression="ADD n :one SET expires = :ttl",
                           ExpressionAttributeValues={":one": 1, ":ttl": ttl}, ReturnValues="UPDATED_NEW")
    if int(r["Attributes"]["n"]) > MAX_PER_IP:
        return "הגעת למספר השאלות המרבי להיום. אפשר לנסות שוב מחר."
    spent = _table.get_item(Key={"pk": f"{PREFIX}day#{day}"}).get("Item", {}).get("usd", 0)
    if float(spent) >= MAX_DAY_USD:
        return "הצ׳אט הגיע למכסה היומית שלו. אפשר לנסות שוב מחר."
    return None


def add_cost(day, usd):
    _table.update_item(Key={"pk": f"{PREFIX}day#{day}"}, UpdateExpression="ADD usd :c SET expires = :ttl",
                       ExpressionAttributeValues={":c": Decimal(str(round(usd, 6))), ":ttl": int(time.time()) + 40 * 86400})


def cost(u):
    i, o, cr, cw = PRICE
    searches = getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
    return (u.input_tokens * i + u.output_tokens * o + (u.cache_read_input_tokens or 0) * cr
            + (u.cache_creation_input_tokens or 0) * cw) / 1e6 + searches * WEB_SEARCH_USD


def validate(body):
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs or len(msgs) > MAX_TURNS:
        return None, "השיחה ארוכה מדי. אפשר להתחיל שיחה חדשה."
    clean = []
    for i, m in enumerate(msgs):
        role, content = m.get("role"), m.get("content")
        if role != ("user" if i % 2 == 0 else "assistant") or not isinstance(content, str) or not content.strip():
            return None, "bad request"
        if role == "user" and len(content) > MAX_CHARS:
            return None, f"השאלה ארוכה מדי (עד {MAX_CHARS} תווים)."
        clean.append({"role": role, "content": content[:20000]})
    if clean[-1]["role"] != "user":
        return None, "bad request"
    return clean, None


def sources_of(content):
    """The web pages the answer cites, in order, without repeats."""
    seen, out = set(), []
    for b in content:
        for c in (getattr(b, "citations", None) or []):
            url = getattr(c, "url", None)
            if url and url not in seen:
                seen.add(url)
                out.append({"url": url, "title": getattr(c, "title", "") or url})
    return out


def run(messages):
    steps, total = [], 0.0
    for _ in range(MAX_STEPS):
        r = client().beta.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM, tools=TOOLS, messages=messages,
            cache_control={"type": "ephemeral"}, output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        total += cost(r.usage)
        if r.stop_reason == "refusal":
            return "לא אוכל לענות על השאלה הזאת.", steps, [], total
        for b in r.content:
            if b.type == "server_tool_use" and b.name == "web_search":
                steps.append({"tool": "web_search", "input": dict(b.input or {})})
        messages.append({"role": "assistant", "content": r.content})
        if r.stop_reason == "pause_turn":  # the server-side search loop paused; resend to continue
            continue
        calls = [b for b in r.content if b.type == "tool_use"]
        if r.stop_reason != "tool_use" or not calls:
            # with web citations the text arrives split into several blocks mid-sentence: join without breaks
            text = "".join(b.text for b in r.content if b.type == "text").strip()
            return text or "לא התקבלה תשובה. נסו לנסח את השאלה אחרת.", steps, sources_of(r.content), total
        results = []
        for b in calls:
            steps.append({"tool": b.name, "input": b.input})
            try:
                out = FUNCS[b.name](**b.input)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
            except Exception as e:  # noqa: BLE001 - the model sees the error and adjusts
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": str(e), "is_error": True})
        messages.append({"role": "user", "content": results})
    return "המחקר נעשה ארוך מדי, ולכן עצרתי. נסו לשאול שאלה ממוקדת יותר.", steps, [], total


def handler(event, context):
    if event.get("requestContext", {}).get("http", {}).get("method") != "POST":
        return reply(405, {"error": "POST only"})
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return reply(400, {"error": "bad request"})
    messages, err = validate(body)
    if err:
        return reply(400, {"error": err})
    # only a salted hash of the IP is stored or logged
    ip = hashlib.sha256((os.environ.get("IP_SALT", "") + event["requestContext"]["http"].get("sourceIp", "?")).encode()).hexdigest()[:16]
    day = datetime.date.today().isoformat()
    limited = check_limits(ip, day)
    if limited:
        return reply(429, {"error": limited})
    ensure_db()
    total = 0.0
    try:
        answer, steps, sources, total = run(messages)
    except anthropic.RateLimitError:
        return reply(503, {"error": "השירות עמוס כרגע. נסו שוב בעוד דקה."})
    except anthropic.APIStatusError as e:
        print(f"api error {e.status_code}: {e.message}")
        return reply(503, {"error": "הצ׳אט אינו זמין כרגע (ייתכן שהמכסה החודשית נוצלה)."})
    except anthropic.APIConnectionError:
        return reply(503, {"error": "הצ׳אט אינו זמין כרגע. נסו שוב."})
    finally:
        if total:
            add_cost(day, total)
    print(json.dumps({"ip": ip, "steps": len(steps), "usd": round(total, 4)}))
    return reply(200, {"answer": answer, "steps": steps, "sources": sources})
