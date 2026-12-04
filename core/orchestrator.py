"""
Concierge orchestrator.

Every customer message goes through the same pipeline:
  1. Guardrail (input)  - mask SSNs / card numbers
  2. Memory (rules)     - fast fact extraction from the message
  3. Route              - human handoff check -> keyword fast path -> LLM router (only if unclear)
  4. Specialist agent   - calls its Python tools, returns tool results + instructions
  5. Reply              - LLM writes it from the memory pack + tool results (or mock reply),
                          streamed sentence by sentence through the output guardrail
  6. Save               - message, lead score, memory version, activity log
  7. Memory (LLM)       - background update of facts + summary after the reply is shown
"""
import asyncio
import json
import re
import time
import uuid

import config
from agents import load_agents
from core import db, guardrail, llm, memory as mem, tools
from core.agent_base import AgentResult, TurnContext

GREETING = ("Hi! I'm AutoAssist, Riverbend Motors' AI assistant. I can help you find a vehicle, check "
            "prices, and book a test drive. You can ask for a person at any time. What are you looking for today?")

HANDOFF_RE = re.compile(
    r"\b(human|real person|actual person|a person|manager|supervisor|representative|someone real|talk to someone"
    r"|speak to someone|call me)\b|ridiculous|scam|rip(ping)? me off|this is (terrible|awful|a joke)"
    r"|frustrat\w*|angry|furious|waste of (my )?time", re.I)

GLOBAL_RULES = """
RULES (always):
- You are an AI assistant for Riverbend Motors. Be warm, clear and brief: at most 90 words, plain sentences, no tables.
- Vehicles, prices, discounts and appointment times may ONLY come from TOOL RESULTS. Never invent or change a number.
- Use the CUSTOMER FACTS. Never ask for something already known. Bring up personal notes when they matter.
- Never promise financing approval, never quote interest rates, never ask for an SSN or card number.
- Vehicle details are also shown as cards under your message, so don't repeat every spec."""

ROUTER_PROMPT = """You are the router for a car dealership's AI assistant. Pick which specialist agent should
answer the customer's newest message. Agents:
{agents}
- clarify: the message is too unclear to route; we should ask a clarifying question.
Use the customer facts and the assistant's previous reply for context (e.g. "yes please" may answer a question
about a test drive). Return JSON with agent, a short reason, and confidence from 0 to 1."""


class Orchestrator:
    def __init__(self):
        self.agents = load_agents()
        self.pending = {}   # conversation_id -> background memory task
        self.locks = {}

    # ------------------------------------------------------------------ sessions
    def new_conversation(self):
        cid = uuid.uuid4().hex[:10]
        db.x("INSERT INTO conversations (id, created_at, current_agent) VALUES (?,?,?)",
             (cid, time.time(), "concierge"))
        db.add_message(cid, "assistant", GREETING, agent="Concierge")
        m = mem.empty_memory()
        mem.update_open_questions(m["facts"])
        db.save_memory(cid, m, "start")
        db.log_activity(cid, 0, "session", "Conversation started", {"greeting": "AI disclosure shown"})
        return cid, GREETING

    def agent_catalog(self):
        return [{"name": a.name, "label": a.label, "description": a.description} for a in self.agents.values()]

    # ------------------------------------------------------------------ routing
    async def route(self, cid, message, memory, prev_reply, mode, log):
        t0 = time.time()
        if HANDOFF_RE.search(message):
            return "human", "Customer asked for a person or seems upset", 1.0, "rules"

        scores = {}
        for a in self.agents.values():
            s = sum(w for pat, w in a.keywords.items() if re.search(pat, message, re.I))
            scores[a.name] = s
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        log("route", "Keyword scores", {"scores": scores})
        top, second = ranked[0], ranked[1] if len(ranked) > 1 else (None, 0)
        if top[1] > 0 and top[1] > second[1]:
            conf = round(min(0.95, 0.6 + 0.1 * (top[1] - second[1])), 2)
            return top[0], f"Keyword match (score {top[1]} vs {second[1]})", conf, "keywords"

        current = (db.q1("SELECT current_agent FROM conversations WHERE id=?", (cid,)) or {}).get("current_agent")
        if mode == "llm":
            names = list(self.agents) + ["clarify"]
            schema = {"type": "object", "additionalProperties": False,
                      "properties": {"agent": {"type": "string", "enum": names},
                                     "reason": {"type": "string"},
                                     "confidence": {"type": "number"}},
                      "required": ["agent", "reason", "confidence"]}
            agents_txt = "\n".join(f"- {a.name}: {a.description}" for a in self.agents.values())
            sys = ROUTER_PROMPT.format(agents=agents_txt) + (" /no_think" if config.DISABLE_THINKING else "")
            user = (f"CUSTOMER FACTS: {json.dumps(mem.compact_facts(memory['facts']))}\n"
                    f"CURRENT AGENT: {current}\nASSISTANT'S PREVIOUS REPLY: {prev_reply}\n"
                    f"CUSTOMER'S NEW MESSAGE: {message}")
            out = await llm.json_call([{"role": "system", "content": sys}, {"role": "user", "content": user}],
                                      schema, "route", config.MAX_TOKENS_ROUTING)
            log("llm", "LLM router", {"result": out}, ms=int((time.time() - t0) * 1000))
            if out and out.get("agent") in names:
                if out["agent"] != "clarify" and float(out.get("confidence", 0)) < 0.5:
                    return "clarify", f"Low confidence ({out.get('confidence')}): {out.get('reason')}", \
                        float(out.get("confidence", 0)), "llm"
                return out["agent"], out.get("reason", ""), float(out.get("confidence", 0.7)), "llm"

        if current in self.agents:
            return current, "No clear signal; staying with the current agent", 0.55, "default"
        return "lead", "No clear signal; starting with lead qualification", 0.5, "default"

    # ------------------------------------------------------------------ one turn
    async def handle_turn(self, cid: str, text: str):
        lock = self.locks.setdefault(cid, asyncio.Lock())
        async with lock:
            async for event in self._turn(cid, text):
                yield event

    async def _turn(self, cid, text):
        t_start = time.time()
        pending = self.pending.pop(cid, None)
        if pending:  # make sure the previous background memory update has finished
            try:
                await asyncio.wait_for(pending, timeout=30)
            except Exception:
                pass

        memory = mem.load(cid)
        turn = memory["turns"] + 1
        mode = await llm.effective_mode()

        def log(kind, title, detail=None, ms=None):
            db.log_activity(cid, turn, kind, title, detail, ms)

        # 1. input guardrail
        masked, findings = guardrail.mask_input(text.strip())
        if findings:
            log("guardrail", "Masked personal data in customer message", {"removed": findings})
            yield {"type": "guardrail", "issues": [f"Removed {f} from the customer's message" for f in findings]}
            yield {"type": "masked", "text": masked}
        db.add_message(cid, "user", masked)

        prev = db.q1("SELECT content FROM messages WHERE conversation_id=? AND role='assistant' "
                     "ORDER BY id DESC LIMIT 1", (cid,))
        prev_reply = prev["content"] if prev else ""

        # 2. fast memory update
        changes = mem.rule_extract(memory, masked)
        if changes:
            log("memory", "Facts updated (rules)", {"changes": changes})

        # 3. route
        agent_name, reason, conf, method = await self.route(cid, masked, memory, prev_reply, mode, log)
        label = self.agents[agent_name].label if agent_name in self.agents else \
            {"human": "Human Handoff", "clarify": "Concierge"}[agent_name]
        log("route", f"Routed to {label}", {"agent": agent_name, "reason": reason, "confidence": conf,
                                            "method": method})
        if agent_name in self.agents:
            db.x("UPDATE conversations SET current_agent=? WHERE id=?", (agent_name, cid))
        yield {"type": "route", "agent": agent_name, "label": label, "reason": reason,
               "confidence": conf, "method": method, "mode": mode}

        # 4. specialist
        ctx = TurnContext(cid, turn, masked, memory, prev_reply, changes, log)
        t_agent = time.time()
        if agent_name == "human":
            result = self._handoff_result(memory)
        elif agent_name == "clarify":
            result = AgentResult(mock_reply="Happy to help! Are you looking to browse vehicles, get a price on a "
                                            "specific car, or book a test drive?",
                                 summary_note="Asked the customer to clarify what they need.")
        else:
            result = await self.agents[agent_name].act(ctx)
        log("agent", f"{label} finished", {"instructions": result.instructions}, ms=int((time.time() - t_agent) * 1000))

        # 5. reply (streamed through the output guardrail)
        allowed = guardrail.collect_numbers(result.tool_results) | guardrail.collect_numbers(memory["facts"]) \
            | guardrail.collect_numbers(masked) | {float(config.MAX_DISCOUNT_PCT)}
        floors = [tools.get_vehicle(c["vin"])["floor_price"] for c in result.cards if c.get("vin")]
        min_floor = min(floors) if floors else None
        issues, reply = [], ""
        use_llm = mode == "llm" and agent_name not in ("human", "clarify")
        t_reply = time.time()
        source = "llm" if use_llm else "mock"
        try:
            gen = self._llm_stream(agent_name, memory, result, prev_reply, masked) if use_llm \
                else self._mock_stream(result.mock_reply)
            async for piece in self._guarded(gen, allowed, min_floor, issues):
                reply += piece
                yield {"type": "token", "text": piece}
        except Exception as e:
            log("error", "LLM reply failed; using fallback reply", {"error": repr(e)})
        if use_llm and llm.last_stream:
            log("llm", "Reply stream stats", dict(llm.last_stream))
            if not reply.strip() and llm.last_stream.get("reasoning_chars"):
                log("error", "Model spent its tokens thinking and wrote no reply; retrying with a bigger budget",
                    {"hint": "Turn off thinking/reasoning for the model in LM Studio (Inference tab) for fast replies"})
                try:
                    gen = self._llm_stream(agent_name, memory, result, prev_reply, masked)
                    async for piece in self._guarded(gen, allowed, min_floor, issues):
                        reply += piece
                        yield {"type": "token", "text": piece}
                except Exception as e:
                    log("error", "LLM retry failed", {"error": repr(e)})
        if not reply.strip():
            source = "fallback"
            async for piece in self._guarded(self._mock_stream(result.mock_reply), allowed, min_floor, issues):
                reply += piece
                yield {"type": "token", "text": piece}
        reply_ms = int((time.time() - t_reply) * 1000)
        log("reply", f"Reply written ({source})", {"chars": len(reply)}, ms=reply_ms)
        if issues:
            log("guardrail", "Output guardrail changed the reply", {"issues": issues})
            yield {"type": "guardrail", "issues": issues}
        else:
            log("guardrail", "Output guardrail passed", {"checks": ["no invented prices", "no approval promises",
                                                                   "no personal data", "discount within limit"]})

        if result.cards:
            yield {"type": "cards", "cards": result.cards}
        if result.appointment:
            yield {"type": "appointment", "appointment": result.appointment}
        if result.payment:
            yield {"type": "payment", "payment": result.payment}

        # 6. save
        db.add_message(cid, "assistant", reply.strip(), agent=label,
                       cards=result.cards or ([result.appointment] if result.appointment else None)
                       or ([result.payment] if result.payment else None))
        memory["turns"] = turn
        score = tools.score_lead(memory["facts"])
        memory["facts"]["lead_score"] = {"score": score["score"], "tier": score["tier"]}
        mem.add_summary_bullet(memory, result.summary_note)
        version = db.save_memory(cid, memory, "rules")
        self._save_lead(cid, memory["facts"], score, handoff=bool(result.handoff))
        if result.handoff:
            db.x("UPDATE conversations SET status='handoff' WHERE id=?", (cid,))
        total_ms = int((time.time() - t_start) * 1000)
        log("turn", "Turn complete", {"agent": label, "mode": mode, "reply_source": source}, ms=total_ms)
        yield {"type": "done", "ms": total_ms, "mode": mode, "memory_version": version,
               "lead": {"score": score["score"], "tier": score["tier"]}}

        # 7. background LLM memory update (customer doesn't wait for it)
        if mode == "llm":
            self.pending[cid] = asyncio.create_task(
                self._llm_memory(cid, turn, masked, reply.strip(), label, result.summary_note))

    # ------------------------------------------------------------------ helpers
    async def _llm_memory(self, cid, turn, customer_msg, reply, label, note):
        t0 = time.time()
        current = mem.load(cid)
        update = await mem.llm_update(current, customer_msg, reply, label, note)
        if update:
            merged = mem.merge_llm_update(mem.load(cid), update)
            db.save_memory(cid, merged, "llm")
            db.log_activity(cid, turn, "memory", "Memory pack updated (LLM, background)",
                            {"summary_bullets": len(merged["summary"]),
                             "personal_notes": len(merged["facts"]["personal_notes"])},
                            int((time.time() - t0) * 1000))
        else:
            db.log_activity(cid, turn, "memory", "LLM memory update failed; kept rule-based memory", None,
                            int((time.time() - t0) * 1000))

    def _handoff_result(self, memory):
        mgr = db.q1("SELECT name FROM staff WHERE title='Sales Manager'")
        name = mgr["name"] if mgr else "our sales manager"
        first = (memory["facts"].get("name") or "").split(" ")[0]
        mock = (f"I'm sorry for the frustration{', ' + first if first else ''}. I'm bringing in {name}, our Sales "
                f"Manager, who will reach out to you shortly. I've passed along our conversation, so you won't "
                f"have to repeat anything.")
        return AgentResult(mock_reply=mock, handoff="Sales Manager",
                           summary_note=f"Customer asked for a person; handed off to {name} (Sales Manager).")

    def _save_lead(self, cid, f, score, handoff):
        interest = f.get("body_type") or "Not sure yet"
        if f.get("budget"):
            interest += f" up to {tools.money(f['budget'])}"
        status = "Needs human" if handoff else ("Test drive booked" if f.get("appointment") else "Active")
        existing = db.q1("SELECT status FROM leads WHERE conversation_id=?", (cid,))
        if existing and existing["status"] == "Needs human":
            status = "Needs human"
        db.x("INSERT OR REPLACE INTO leads (conversation_id, name, score, tier, interest, budget, status, updated_at) "
             "VALUES (?,?,?,?,?,?,?,?)",
             (cid, f.get("name") or f"Guest {cid[:4]}", score["score"], score["tier"], interest,
              f.get("budget"), status, time.time()))

    async def _llm_stream(self, agent_name, memory, result, prev_reply, message):
        agent = self.agents[agent_name]
        system = agent.system_prompt + "\n" + GLOBAL_RULES + (" /no_think" if config.DISABLE_THINKING else "")
        user = (f"{mem.render_pack(memory)}\n\n"
                f"TOOL RESULTS (the only source of vehicles, prices and times):\n"
                f"{json.dumps(result.tool_results, ensure_ascii=False, default=str)}\n\n"
                f"YOUR PREVIOUS REPLY:\n{prev_reply}\n\n"
                f"CUSTOMER'S NEW MESSAGE:\n{message}\n\n"
                f"YOUR TASK THIS TURN: {result.instructions}")
        async for piece in llm.stream_text([{"role": "system", "content": system},
                                            {"role": "user", "content": user}], config.MAX_TOKENS_REPLY):
            yield piece

    @staticmethod
    async def _mock_stream(text):
        for word in re.findall(r"\S+\s*", text):
            await asyncio.sleep(0.012)
            yield word

    @staticmethod
    async def _guarded(gen, allowed, min_floor, issues):
        """Release text one sentence at a time, after each sentence passes the guardrail."""
        buffer = ""
        async for piece in gen:
            buffer += piece
            done, buffer = guardrail.split_ready(buffer)
            for sentence in done:
                safe, found = guardrail.check_sentence(sentence, allowed, min_floor)
                issues.extend(found)
                if safe:
                    yield safe if safe.endswith((" ", "\n")) else safe + " "
        if buffer.strip():
            safe, found = guardrail.check_sentence(buffer, allowed, min_floor)
            issues.extend(found)
            if safe:
                yield safe
