"""Full-text search for madadim.net/laws: AWS Lambda behind a Function URL (no Claude, no API cost).

POST {"q": "<any string, 2-200 characters>"}  (optionally "law": <pageid> for every hit in one law)
-> {"q": normalized query, "total": hits (capped), "capped": bool,
    "laws": [{"id", "n", "hits": [[i, anchor, number, before, match, after], ...]}, ...]}

The query is an exact substring after textnorm.norm (niqqud, quote and dash variants ignored), over
every provision's heading + text, in data/laws_search.db (FTS5 trigram), copied from S3 to /tmp on a
cold start. Laws come back ordered by hit count; snippets for the first ones only.
"""
import hashlib
import json
import os
import sqlite3
import time

import boto3

from textnorm import norm

DB_PATH = "/tmp/laws_search.db"
MAX_HITS = 5000          # rows read per query
SNIP_LAWS = 150          # laws that get snippets
SNIP_PER_LAW = 3
MAX_PER_IP = int(os.environ.get("MAX_PER_IP", "1500"))
_db = None


def db():
    global _db
    if _db is None:
        if not os.path.exists(DB_PATH):
            boto3.client("s3").download_file(os.environ["DB_BUCKET"], os.environ.get("DB_KEY", "laws_search.db"),
                                             DB_PATH + ".part")
            os.replace(DB_PATH + ".part", DB_PATH)
        _db = sqlite3.connect(f"file:{DB_PATH}?mode=ro&immutable=1", uri=True, check_same_thread=False)
    return _db


def reply(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json; charset=utf-8"},
            "body": json.dumps(body, ensure_ascii=False)}


def over_limit(event):
    """Per-IP daily counter in the chat's DynamoDB table (key prefix s#; IP only as a salted hash)."""
    table = os.environ.get("USAGE_TABLE")
    if not table:
        return False
    ip = (event.get("requestContext") or {}).get("http", {}).get("sourceIp", "?")
    day = time.strftime("%Y-%m-%d", time.gmtime())
    h = hashlib.sha256((os.environ.get("IP_SALT", "") + ip).encode()).hexdigest()[:16]
    try:
        r = boto3.client("dynamodb").update_item(
            TableName=table, Key={"pk": {"S": f"s#ip#{h}#{day}"}},
            UpdateExpression="ADD n :one SET expires = if_not_exists(expires, :exp)",
            ExpressionAttributeValues={":one": {"N": "1"}, ":exp": {"N": str(int(time.time()) + 3 * 86400)}},
            ReturnValues="UPDATED_NEW")
        return int(r["Attributes"]["n"]["N"]) > MAX_PER_IP
    except Exception:
        return False  # the counter is a guard, not a dependency


def snippet(text, q):
    pos = text.lower().find(q.lower())
    if pos < 0:
        return ["", "", text[:160]]
    a, b = max(0, pos - 70), min(len(text), pos + len(q) + 110)
    if a > 0:
        sp = text.find(" ", a, pos)
        a = sp + 1 if sp >= 0 else a
    if b < len(text):
        sp = text.rfind(" ", pos + len(q), b)
        b = sp if sp > 0 else b
    return [("…" if a > 0 else "") + text[a:pos], text[pos:pos + len(q)],
            text[pos + len(q):b] + ("…" if b < len(text) else "")]


def search(q, law=None):
    con = db()
    if len(q) < 3:
        # the trigram index can't serve 1-2 characters; older SQLite (the Lambda runtime's) then
        # returns nothing for LIKE, so scan explicitly (~0.6 s)
        where, args = "instr(lower(t.text), ?) > 0", [q.lower()]
    else:
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = "t.text LIKE ? ESCAPE '\\'" if like != q else "t.text LIKE ?"
        args = [f"%{like}%"]
    if law:
        where += " AND p.pageid = ?"
        args.append(int(law))
    rows = con.execute(f"SELECT t.rowid, p.pageid FROM t JOIN prov p ON p.id = t.rowid WHERE {where} "
                       f"ORDER BY t.rowid LIMIT {MAX_HITS + 1}", args).fetchall()
    capped = len(rows) > MAX_HITS
    rows = rows[:MAX_HITS]
    groups = {}
    for rowid, pid in rows:
        groups.setdefault(pid, []).append(rowid)
    order = sorted(groups, key=lambda p: -len(groups[p]))
    out = []
    for k, pid in enumerate(order):
        ids = groups[pid]
        item = {"id": pid, "n": len(ids)}
        if k < SNIP_LAWS:
            take = ids if law else ids[:SNIP_PER_LAW]
            hits = []
            for rowid in take:
                i, anchor, number = con.execute("SELECT i, anchor, number FROM prov WHERE id = ?", (rowid,)).fetchone()
                text = con.execute("SELECT text FROM t WHERE rowid = ?", (rowid,)).fetchone()[0]
                hits.append([i, anchor, number, *snippet(text, q)])
            item["hits"] = hits
        out.append(item)
    return {"q": q, "total": len(rows), "capped": capped, "laws": out}


def handler(event, context):
    if (event.get("requestContext") or {}).get("http", {}).get("method") == "OPTIONS":
        return reply(204, {})
    try:
        body = json.loads(event.get("body") or "{}")
    except ValueError:
        return reply(400, {"error": "bad json"})
    q = norm(str(body.get("q") or "")).strip()
    if len(q) < 2 or len(q) > 200:
        return reply(400, {"error": "החיפוש צריך להיות באורך 2 עד 200 תווים"})
    if over_limit(event):
        return reply(429, {"error": "הגעתם למכסת החיפושים היומית"})
    t = time.time()
    res = search(q, body.get("law"))
    res["ms"] = round((time.time() - t) * 1000)
    return reply(200, res)
