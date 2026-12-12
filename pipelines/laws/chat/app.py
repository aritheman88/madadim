"""AWS Lambda behind a Function URL: the chat box on madadim.net/laws.

POST {"messages": [{"role": "user"|"assistant", "content": "..."}]}  (text only; last one is the user's)
-> {"answer": "...", "steps": [{"tool": ..., "input": {...}}]}  or  {"error": "..."}

The model researches with the lawtools.py tools over laws.db, which is copied from S3 to /tmp on a
cold start. Guards against a public endpoint draining the API budget:
  - per IP: MAX_PER_IP questions a day; site-wide: MAX_DAY_USD a day (DynamoDB counters)
  - MAX_TURNS per conversation, MAX_CHARS per message, MAX_STEPS model calls per question
  - the Console workspace's own $50/month limit stops everything regardless
"""
import datetime
import hashlib
import json
import os
import time
from decimal import Decimal

import boto3

DB_PATH = "/tmp/laws.db"
os.environ.setdefault("LAWS_DB", DB_PATH)
import lawtools  # noqa: E402

import anthropic  # noqa: E402

MODEL = "claude-sonnet-5-5"
PRICE = (2.00, 10.00, 0.10, 2.50)  # $/1M: input, output, cache read, cache write
MAX_STEPS = 20
WEB_SEARCH_USD = 0.01     # $10 per 1,000 searches, plus the result text as input tokens
MAX_TURNS = 12          # messages per conversation (6 questions)
MAX_CHARS = 2000
MAX_PER_IP = int(os.environ.get("MAX_PER_IP", "30"))
MAX_DAY_USD = float(os.environ.get("MAX_DAY_USD", "3"))
TABLE = os.environ.get("USAGE_TABLE", "madadim-laws-chat-usage")

SYSTEM = """You are the research assistant on madadim.net/laws, a public site about Israeli legislation;
most users write in Hebrew. You have the full text of every law, ordinance, regulation and order in Hebrew
Wikisource's Open Law Book (ספר החוקים הפתוח, snapshot of 2026-12-01) through the law tools, and web search.

How to research:
1. Start from what you know. Before searching, sketch the map of the field from your own knowledge: every
   law, regulation, order and authority that plausibly applies (for an importer of electrical goods that
   means standards, energy efficiency, wireless/communications, e-waste, consumer protection, product
   liability, customs and purchase tax, and so on). Do not limit yourself to what a title search returns.
2. Confirm every item in the corpus: find_law to locate it, then get_sections / search_text to read the
   provisions that matter. Read the operative sections of the main laws, not only their titles.
   search_text across all laws finds obligations a title search misses (e.g. "לא ייבא" finds every import ban).
   Use citations, define and related_laws to follow connections between laws.
3. Use web search for what the corpus cannot show: recent amendments and reforms, regulators' current
   practice, dates of entry into force, and anything newer than the snapshot. Prefer official sources
   (gov.il, knesset.gov.il, nevo, the regulator's site).

How to answer (in the language of the question):
- Lead with a short direct answer, then the details grouped by topic. A narrow question gets a short answer;
  a broad "which laws apply" question may be longer (up to about 500 words), but no padding.
- Cite every law and provision you confirmed with a link the site opens, in this exact markdown form:
  [סעיף 9 לחוק חופש המידע](#/279/סעיף 9) or, for a whole law, [חוק חופש המידע](#/279). The number in square
  brackets in tool output is the law's id; the anchor is as the tools show it (סעיף N, תוספת ראשונה ...).
  Quote the operative words of the key provisions.
- Anything you state from your own knowledge that you could not confirm in the corpus: mark it
  "(לא אומת בנוסח החוק)".
- Facts from the web go in their own clearly labelled part ("עדכונים מהרשת"), each with its source as a
  markdown link [title](https://...). Never present web material as the text of the law.
- The corpus text may lag recent amendments; say so when it matters. This is not legal advice.
- Questions unrelated to Israeli law: say briefly that this assistant only researches legislation.

"""

TOOLS = [
    {"name": "find_law", "description": lawtools.find_law.__doc__, "input_schema": {
        "type": "object", "properties": {"query": {"type": "string"}, "kind": {"type": "string"},
                                         "limit": {"type": "integer"}}, "required": ["query"]}},
    {"name": "search_text", "description": lawtools.search_text.__doc__, "input_schema": {
        "type": "object", "properties": {"query": {"type": "string"}, "law": {"type": "string"},
                                         "limit": {"type": "integer"}, "expand_prefixes": {"type": "boolean"}},
        "required": ["query"]}},
    {"name": "get_law", "description": lawtools.get_law.__doc__, "input_schema": {
        "type": "object", "properties": {"law": {"type": "string"}}, "required": ["law"]}},
    {"name": "get_sections", "description": lawtools.get_sections.__doc__, "input_schema": {
        "type": "object", "properties": {"law": {"type": "string"}, "sections": {"type": "array", "items": {"type": "string"}},
                                         "include_refs": {"type": "boolean"}}, "required": ["law", "sections"]}},
    {"name": "citations", "description": lawtools.citations.__doc__, "input_schema": {
        "type": "object", "properties": {"law": {"type": "string"}, "section": {"type": "string"},
                                         "direction": {"type": "string", "enum": ["in", "out", "both"]},
                                         "limit": {"type": "integer"}}, "required": ["law"]}},
    {"name": "define", "description": lawtools.define.__doc__, "input_schema": {
        "type": "object", "properties": {"term": {"type": "string"}, "law": {"type": "string"},
                                         "limit": {"type": "integer"}}, "required": ["term"]}},
    {"name": "related_laws", "description": lawtools.related_laws.__doc__, "input_schema": {
        "type": "object", "properties": {"law": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["law"]}},
]
TOOLS.append({"type": "web_search_20260318", "name": "web_search", "max_uses": 4,
              "user_location": {"type": "approximate", "timezone": "Asia/Jerusalem"}})
FUNCS = {name: getattr(lawtools, name) for name in lawtools.TOOL_NAMES}

_client = None
_table = boto3.resource("dynamodb").Table(TABLE)


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], max_retries=2, timeout=150)
    return _client


def ensure_db():
    if not os.path.exists(DB_PATH):
        t0 = time.time()
        boto3.client("s3").download_file(os.environ["DB_BUCKET"], os.environ.get("DB_KEY", "laws.db"), DB_PATH + ".part")
        os.replace(DB_PATH + ".part", DB_PATH)
        print(f"db downloaded in {time.time() - t0:.1f}s")


def reply(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json; charset=utf-8"},
            "body": json.dumps(body, ensure_ascii=False)}


def check_limits(ip, day):
    """Count this question; refuse when the IP or the site has used its share today."""
    ttl = int(time.time()) + 3 * 86400
    r = _table.update_item(Key={"pk": f"ip#{ip}#{day}"}, UpdateExpression="ADD n :one SET expires = :ttl",
                           ExpressionAttributeValues={":one": 1, ":ttl": ttl}, ReturnValues="UPDATED_NEW")
    if int(r["Attributes"]["n"]) > MAX_PER_IP:
        return "הגעת למספר השאלות המרבי להיום. אפשר לנסות שוב מחר."
    spent = _table.get_item(Key={"pk": f"day#{day}"}).get("Item", {}).get("usd", 0)
    if float(spent) >= MAX_DAY_USD:
        return "הצ׳אט הגיע למכסה היומית שלו. אפשר לנסות שוב מחר."
    return None


def add_cost(day, usd):
    _table.update_item(Key={"pk": f"day#{day}"}, UpdateExpression="ADD usd :c SET expires = :ttl",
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
