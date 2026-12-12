"""Measure what the laws chat would cost: real questions through the server.py tools on the Claude API.

    .venv/Scripts/python chat_cost_test.py [--model claude-sonnet-5-5] [--key-env path/to/.env]

Logs every API call's token usage and writes transcripts + a summary to data/cost_test/.
Stops early if the running cost passes MAX_USD. This is also the prototype of the chat backend.
"""
import argparse
import json
import os
import time

import anthropic

import lawtools as server

PRICES = {  # $/1M tokens: input, output, cache read, cache write (5-minute TTL = 1.25x input)
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
MAX_USD = 8.0
MAX_STEPS = 15  # API calls per question

S = {"type": "string"}
TOOLS = [
    dict(name="find_law", description=server.find_law.__doc__,
         input_schema=dict(type="object", properties=dict(query=S, kind=S, limit={"type": "integer"}), required=["query"])),
    dict(name="search_text", description=server.search_text.__doc__,
         input_schema=dict(type="object", properties=dict(query=S, law=S, limit={"type": "integer"},
                                                          expand_prefixes={"type": "boolean"}), required=["query"])),
    dict(name="get_law", description=server.get_law.__doc__,
         input_schema=dict(type="object", properties=dict(law=S), required=["law"])),
    dict(name="get_sections", description=server.get_sections.__doc__,
         input_schema=dict(type="object", properties=dict(law=S, sections={"type": "array", "items": S},
                                                          include_refs={"type": "boolean"}), required=["law", "sections"])),
    dict(name="citations", description=server.citations.__doc__,
         input_schema=dict(type="object", properties=dict(law=S, section=S, direction=S, limit={"type": "integer"}), required=["law"])),
    dict(name="define", description=server.define.__doc__,
         input_schema=dict(type="object", properties=dict(term=S, law=S, limit={"type": "integer"}), required=["term"])),
    dict(name="related_laws", description=server.related_laws.__doc__,
         input_schema=dict(type="object", properties=dict(law=S, limit={"type": "integer"}), required=["law"])),
]
FUNCS = {t["name"]: getattr(server, t["name"]) for t in TOOLS}

SYSTEM = server.INSTRUCTIONS + """
Answer in the language of the question, concisely (a few paragraphs at most), citing law and section for each point."""

# Each entry is one chat; a list is a chat with follow-up questions.
CHATS = [
    ["מה חייבת רשות ציבורית לפרסם לפי חוק חופש המידע, ובאילו מקרים מותר לה לסרב לבקשת מידע?",
     "ומה אפשר לעשות אם הרשות לא עונה לבקשה בזמן?"],
    ["איזה חוק מסדיר את פעילות השדלנים (לוביסטים) בכנסת, ומה החובות שהוא מטיל עליהם?"],
    ["מהי ההגדרה של \"עובד הציבור\" בחוק העונשין, ואילו חוקים אחרים משתמשים בהגדרה הזאת?"],
    ["מה חובות האישור והדיווח של חברה ציבורית לגבי עסקה עם בעל השליטה בה?"],
]


def load_key(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            k, _, v = line.strip().partition("=")
            if k.strip() == "ANTHROPIC_API_KEY":
                return v.strip().strip('"').strip("'")
    raise SystemExit(f"No ANTHROPIC_API_KEY in {path}")


def cost(u, model):
    i, o, cr, cw = PRICES[model]
    return (u.input_tokens * i + u.output_tokens * o + (u.cache_read_input_tokens or 0) * cr
            + (u.cache_creation_input_tokens or 0) * cw) / 1e6


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--key-env", default=os.path.join(server.HERE, "..", "..", "..", "slice", ".env"))
    args = ap.parse_args()
    client = anthropic.Anthropic(api_key=load_key(args.key_env))
    out_dir = os.path.join(server.HERE, "data", "cost_test")
    os.makedirs(out_dir, exist_ok=True)

    total, rows, transcripts = 0.0, [], []
    for c, chat in enumerate(CHATS, 1):
        messages = []
        for q, question in enumerate(chat, 1):
            messages.append({"role": "user", "content": question})
            qcost, t0, steps, tools_used = 0.0, time.time(), 0, []
            usage_sum = dict(input=0, output=0, cache_read=0, cache_write=0)
            while True:
                steps += 1
                r = client.messages.create(
                    model=args.model, max_tokens=16000, system=SYSTEM, tools=TOOLS, messages=messages,
                    cache_control={"type": "ephemeral"}, output_config={"effort": "medium"})
                u = r.usage
                qcost += cost(u, args.model)
                usage_sum["input"] += u.input_tokens
                usage_sum["output"] += u.output_tokens
                usage_sum["cache_read"] += u.cache_read_input_tokens or 0
                usage_sum["cache_write"] += u.cache_creation_input_tokens or 0
                messages.append({"role": "assistant", "content": r.content})
                calls = [b for b in r.content if b.type == "tool_use"]
                if r.stop_reason != "tool_use" or not calls or steps >= MAX_STEPS or total + qcost > MAX_USD:
                    break
                results = []
                for b in calls:
                    tools_used.append(b.name)
                    try:
                        res = FUNCS[b.name](**b.input)
                        results.append({"type": "tool_result", "tool_use_id": b.id, "content": res})
                    except Exception as e:  # noqa: BLE001 - report the tool error to the model
                        results.append({"type": "tool_result", "tool_use_id": b.id, "content": str(e), "is_error": True})
                messages.append({"role": "user", "content": results})
            total += qcost
            answer = "\n".join(b.text for b in r.content if b.type == "text")
            row = dict(chat=c, q=q, steps=steps, tools=len(tools_used), cost=round(qcost, 4),
                       seconds=round(time.time() - t0), stop=r.stop_reason, **usage_sum)
            rows.append(row)
            transcripts.append(dict(**row, question=question, tools_used=tools_used, answer=answer))
            print(json.dumps(row, ensure_ascii=False), flush=True)
            if total > MAX_USD:
                print(f"Stopped: spend passed ${MAX_USD}")
                break
        if total > MAX_USD:
            break

    stamp = time.strftime("%Y%m%d_%H%M")
    with open(os.path.join(out_dir, f"{args.model}_{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump(dict(model=args.model, total_usd=round(total, 4), rows=transcripts), f, ensure_ascii=False, indent=1)
    print(f"TOTAL ${total:.3f} over {len(rows)} questions -> {out_dir}")


if __name__ == "__main__":
    main()
