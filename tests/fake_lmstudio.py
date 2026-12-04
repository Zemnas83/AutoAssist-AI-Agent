"""
A tiny fake of LM Studio's OpenAI-compatible server, for testing the LLM code
path without downloading a model.

It deliberately misbehaves a little, like small local models do:
  - wraps answers in <think>...</think> blocks
  - sometimes invents a price in its reply (the guardrail must remove it)
  - sometimes promises "guaranteed approval" (the guardrail must block it)

Run on its own:  python tests/fake_lmstudio.py   (listens on port 1235)
"""
import json
import re
import threading
import time

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
MODEL = "fake-qwen3-8b"


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model"}]}


def _route(user):
    msg = user.split("CUSTOMER'S NEW MESSAGE:")[-1].lower()
    if re.search(r"allerg|dog|kids|retriever", msg):
        return {"agent": "lead", "reason": "Customer is sharing personal details", "confidence": 0.8}
    if re.search(r"test drive|book|come see", msg):
        return {"agent": "scheduling", "reason": "Wants an appointment", "confidence": 0.9}
    if re.search(r"show|price|truck|suv|sedan", msg):
        return {"agent": "inventory", "reason": "Asking about vehicles", "confidence": 0.85}
    return {"agent": "lead", "reason": "General conversation", "confidence": 0.6}


def _memory(user):
    cur = json.loads(user.split("CURRENT MEMORY:\n")[1].split("\n\nLATEST EXCHANGE")[0])
    facts = cur["facts"]
    exchange = user.split("LATEST EXCHANGE:\n")[1]
    cust = exchange.split("\n")[0].replace("Customer: ", "")
    notes = list(facts.get("personal_notes", []))
    if "golden retriever" in cust.lower():
        notes.append({"note": "Family dog is a golden retriever (sheds a lot)",
                      "why": "easy-to-clean seats and cargo liner"})
    out = {
        "name": facts.get("name"), "budget": facts.get("budget"), "body_type": facts.get("body_type"),
        "must_haves": facts.get("must_haves", []), "deal_breakers": facts.get("deal_breakers", []),
        "timeline": facts.get("timeline"), "trade_in": facts.get("trade_in"),
        "payment_method": facts.get("payment_method"),
        "cars_liked": [{"title": t, "why": "customer said they liked it"} for t in facts.get("cars_liked", [])],
        "cars_rejected": [], "personal_notes": notes, "changes": facts.get("changes", []),
    }
    summary = (cur.get("summary") or [])[-9:] + [f"Customer said: {cust[:80]}"]
    return {"facts": out, "summary": summary}


def _reply(user):
    msg = user.split("CUSTOMER'S NEW MESSAGE:")[-1].lower()
    marker = "TOOL RESULTS (the only source of vehicles, prices and times):\n"
    data = json.loads(user.split(marker)[1].split("\n\n")[0]) if marker in user else {}
    text = "<think>Let me look at the tool results first.</think>"
    if "vehicles" in data and data["vehicles"]:
        v = data["vehicles"][0]
        text += (f"Great news! The {v['title']} at ${v['price']:,} is a strong fit for you. "
                 f"I could also do it for $9,999 today. ")  # invented price: guardrail must remove
        text += "Would you like to book a test drive?"
    elif "pricing" in data:
        p = data["pricing"]
        text += f"The best I can do on the {p['vehicle']} is ${p['offer_price']:,}. Want to come see it?"
    elif "booking" in data:
        b = data["booking"]
        text += f"Done! You're booked for {b['when']} with {b['rep']}. Bring your driver's license."
    elif "guarantee" in msg or "approv" in msg:
        text += "Don't worry, you are guaranteed approval for financing! Please don't share your SSN here."
    else:
        text += "Thanks for sharing that! What's your budget and timeline?"
    return text


@app.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    user = body["messages"][-1]["content"]
    rf = body.get("response_format")
    if rf and rf.get("type") == "json_schema":
        name = rf["json_schema"]["name"]
        content = json.dumps(_route(user) if name == "route" else _memory(user))
        return JSONResponse({"id": "x", "object": "chat.completion", "created": int(time.time()), "model": MODEL,
                             "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                          "finish_reason": "stop"}]})
    text = _reply(user)
    if body.get("stream"):
        async def gen():
            for i in range(0, len(text), 6):
                chunk = {"id": "x", "object": "chat.completion.chunk", "created": int(time.time()), "model": MODEL,
                         "choices": [{"index": 0, "delta": {"content": text[i:i + 6]}, "finish_reason": None}]}
                yield f"data: {json.dumps(chunk)}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    return JSONResponse({"id": "x", "object": "chat.completion", "created": int(time.time()), "model": MODEL,
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                      "finish_reason": "stop"}]})


def start_in_background(port=1235):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    time.sleep(1.5)
    return server


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=1235)
