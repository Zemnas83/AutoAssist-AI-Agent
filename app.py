"""
AutoAssist web server.

Run:  python app.py     then open http://localhost:8000
"""
import json
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config
from core import db, llm, memory as mem, tools
from core.orchestrator import Orchestrator
from core.scenarios import SCENARIOS

STATIC = os.path.join(config.BASE_DIR, "static")

orchestrator: Orchestrator = None


@asynccontextmanager
async def lifespan(_app):
    await startup()
    yield


async def startup():
    global orchestrator
    db.init_db()
    tools.reset_model()
    orchestrator = Orchestrator()
    status = await llm.refresh_status(force=True)
    print(f"\n  AutoAssist running at http://{config.HOST}:{config.PORT}")
    print(f"  Mode setting: {llm.configured_mode()} | LM Studio: "
          f"{'connected, model ' + str(status['model']) if status['connected'] else 'not reachable at ' + config.LMSTUDIO_BASE_URL + ' (mock mode)'}")
    if status["connected"] and not status.get("model_listed"):
        print(f"  WARNING: LM Studio does not list a model called '{status['model']}'. "
              f"Available: {', '.join(status['models']) or 'none'}. Set LMSTUDIO_MODEL in .env.")
    print(f"  Agents loaded: {', '.join(orchestrator.agents)}\n")


app = FastAPI(title="AutoAssist", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


# ------------------------------------------------------------------ status / settings

@app.get("/api/status")
async def status():
    s = await llm.refresh_status()
    return {"mode_setting": llm.configured_mode(), "effective_mode": await llm.effective_mode(),
            "lmstudio_connected": s["connected"], "model": s["model"], "models": s["models"],
            "model_listed": s.get("model_listed", False),
            "base_url": config.LMSTUDIO_BASE_URL, "agents": orchestrator.agent_catalog()}


class ModeIn(BaseModel):
    mode: str


@app.post("/api/mode")
async def set_mode(body: ModeIn):
    if body.mode not in ("auto", "llm", "mock"):
        raise HTTPException(400, "mode must be auto, llm or mock")
    llm.set_mode(body.mode)
    return await status()


@app.get("/api/scenarios")
async def scenarios():
    return SCENARIOS


@app.post("/api/reset")
async def reset():
    global orchestrator
    db.init_db()
    tools.reset_model()
    orchestrator = Orchestrator()
    return {"ok": True}


# ------------------------------------------------------------------ conversation

@app.post("/api/session")
async def new_session():
    cid, greeting = orchestrator.new_conversation()
    return {"conversation_id": cid, "greeting": greeting}


@app.get("/api/conversation/{cid}")
async def get_conversation(cid: str):
    conv = db.q1("SELECT * FROM conversations WHERE id=?", (cid,))
    if not conv:
        raise HTTPException(404, "conversation not found")
    msgs = db.q("SELECT role, agent, content, cards FROM messages WHERE conversation_id=? ORDER BY id", (cid,))
    for m in msgs:
        m["cards"] = json.loads(m["cards"]) if m["cards"] else None
    return {"conversation": conv, "messages": msgs}


class ChatIn(BaseModel):
    conversation_id: str
    message: str


@app.post("/api/chat")
async def chat(body: ChatIn):
    if not db.q1("SELECT id FROM conversations WHERE id=?", (body.conversation_id,)):
        raise HTTPException(404, "conversation not found")
    if not body.message.strip():
        raise HTTPException(400, "empty message")

    async def events():
        try:
            async for ev in orchestrator.handle_turn(body.conversation_id, body.message[:2000]):
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        except Exception as e:  # never leave the chat hanging
            db.log_activity(body.conversation_id, None, "error", "Turn failed", {"error": repr(e)})
            yield f"data: {json.dumps({'type': 'token', 'text': 'Sorry, something went wrong on my side. Could you say that again?'})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'ms': 0, 'error': repr(e)})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ dealer dashboard

@app.get("/api/dashboard")
async def dashboard(cid: str = None):
    leads = db.q("SELECT * FROM leads ORDER BY score DESC")
    appts = db.q("SELECT * FROM appointments ORDER BY slot_date, hour")
    for a in appts:
        a["when"] = f"{tools.day_label(a['slot_date'])} at {tools.hour_label(a['hour'])}"

    turns = db.q("SELECT ms FROM activity_log WHERE kind='turn' AND ms IS NOT NULL")
    stats = {
        "leads": len(leads),
        "hot_leads": sum(1 for l in leads if l["tier"] == "Hot"),
        "test_drives": len(appts),
        "avg_response_ms": int(sum(t["ms"] for t in turns) / len(turns)) if turns else None,
        "turns": len(turns),
        "guardrail_actions": db.q1("SELECT COUNT(*) AS n FROM activity_log WHERE kind='guardrail' "
                                   "AND title NOT LIKE '%passed%'")["n"],
        "handoffs": sum(1 for l in leads if l["status"] == "Needs human"),
    }

    memory_view, activity = None, []
    if cid:
        m, version, source = db.latest_memory(cid)
        if m:
            versions = db.q1("SELECT COUNT(*) AS n FROM memory_versions WHERE conversation_id=?", (cid,))["n"]
            memory_view = {"facts": mem.compact_facts(m["facts"]), "summary": m["summary"],
                           "version": version, "source": source, "versions": versions,
                           "turns": m.get("turns", 0),
                           "prompt_preview": mem.render_pack(m)}
        activity = db.q("SELECT turn, kind, title, detail, ms, created_at FROM activity_log "
                        "WHERE conversation_id=? ORDER BY id DESC LIMIT 120", (cid,))
        for a in activity:
            a["detail"] = json.loads(a["detail"]) if a["detail"] else None

    def rate(rows):
        return round(100 * sum(r["converted"] for r in rows) / len(rows), 1) if rows else 0

    hist = db.q("SELECT * FROM leads_history")
    insights = {
        "by_timeline": [{"label": t, "rate": rate([r for r in hist if r["timeline"] == t])}
                        for t in ["This week", "This month", "1-3 months", "Just browsing"]],
        "by_response": [
            {"label": "Under 15 min", "rate": rate([r for r in hist if r["response_time_min"] <= 15])},
            {"label": "15-60 min", "rate": rate([r for r in hist if 15 < r["response_time_min"] <= 60])},
            {"label": "1-2 hours", "rate": rate([r for r in hist if 60 < r["response_time_min"] <= 120])},
            {"label": "Over 2 hours", "rate": rate([r for r in hist if r["response_time_min"] > 120])},
        ],
        "by_test_drive": [{"label": "Took a test drive", "rate": rate([r for r in hist if r["test_drive_taken"]])},
                          {"label": "No test drive", "rate": rate([r for r in hist if not r["test_drive_taken"]])}],
        "history_size": len(hist),
        "base_rate": rate(hist),
    }
    return {"stats": stats, "leads": leads, "appointments": appts, "memory": memory_view,
            "activity": activity, "insights": insights}


if __name__ == "__main__":
    uvicorn.run("app:app", host=config.HOST, port=config.PORT, reload=False)
