# AutoAssist: Agentic AI for Riverbend Motors

AutoAssist is a working prototype of a multi-agent AI system for a fictional mid-sized car dealership. A **Concierge orchestrator** reads each customer message and sends it to one of four specialist agents, switching between them as the conversation changes:

| Agent | What it does |
| --- | --- |
| **Lead Agent** | Learns budget, vehicle type, timeline, trade-in and payment method through conversation; scores the lead 0–100 (Hot / Warm / Cold) |
| **Inventory Agent** | Searches 300 vehicles, recommends the top 3 with reasons tied to the customer's needs, offers prices within dealer limits |
| **Scheduling Agent** | Books test drives from plain language ("Saturday morning"), assigns a salesperson, confirms |
| **Finance Agent** | Estimates monthly payments (48/60/72 months) from 5 lenders by credit range and down payment, lists the documents to bring, and hands real applications to the finance manager. It never promises approval |

A rules-based **guardrail** checks every message in and out. The LLM handles conversation, and plain Python code produces every price, score and time slot. The AI remembers customers through a compact **memory pack** (facts sheet + personal notes + summary bullets) instead of the full chat history.

Everything runs locally and free: **LM Studio** for the LLM, **SQLite** for the CRM, and fake data generated with a fixed seed.

---

## 1. Requirements (Mac)

- macOS with Python 3.10 or newer. Check with `python3 --version` in Terminal. If it's missing, install it from [python.org](https://www.python.org/downloads/macos/) or with Homebrew: `brew install python`
- [LM Studio](https://lmstudio.ai) 0.3.6 or newer (optional: the app runs in **mock mode** without it)
- An Apple Silicon Mac (M1 or newer) with 16 GB of memory is comfortable for an 8B model

## 2. Install and run (5 minutes)

Open **Terminal** and run:

```bash
# 1. Go to the project folder (adjust the path to wherever you unzipped it)
cd ~/Downloads/autoassist

# 2. Create a virtual environment and install packages
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. Start the app
python3 app.py
```

Open **http://localhost:8000** in Safari or Chrome. The header shows whether the app is using LM Studio or mock mode. Press `Ctrl + C` in Terminal to stop the app.

**Next time**, you only need:

```bash
cd ~/Downloads/autoassist
source .venv/bin/activate
python3 app.py
```

On startup the app generates the fake data (`data/generate.py`, seed 42) and rebuilds the database, so every run starts from the same data.

> Windows users: use `python` instead of `python3`, `.venv\Scripts\activate` instead of `source .venv/bin/activate`, and `copy` instead of `cp`.

## 3. Connect LM Studio

The project's `.env` file is already set up for this:

| LM Studio shows (Developer → Local Server) | `.env` setting |
| --- | --- |
| Reachable at `http://127.0.0.1:1234` | `LMSTUDIO_BASE_URL=http://127.0.0.1:1234/v1` |
| API Model Identifier `qwen3.5-9b` | `LMSTUDIO_MODEL=qwen3.5-9b` |

Steps:

1. In LM Studio, open **Developer → Local Server** and switch **Status** to **Running**.
2. Load **Qwen3.5 9B**. Click **Load Model**, or just leave just-in-time loading on and let the first request load it. If you can, set the context length to at least 8192 in the load settings.
3. Check the connection from Terminal (inside the project folder, with the virtual environment active):

   ```bash
   python3 check_lmstudio.py
   ```

   You should see four green checks: server running, model found, JSON works, streaming works.
4. Start the app with `python3 app.py`. The header should show **LM Studio · qwen3.5-9b**.

If you switch models later, copy the new model's **API Model Identifier** from LM Studio into `LMSTUDIO_MODEL` in `.env` and restart the app. The header dropdown switches between **Auto**, **LM Studio**, and **Mock** without a restart.

**About "thinking":** Qwen3.5 is a reasoning model. By default it "thinks" silently before answering, which makes chat replies slow and can use up the reply's token budget. `DISABLE_THINKING=true` (the default) asks the model to skip that. LM Studio may ignore that request. If `check_lmstudio.py` says **Thinking is ON**, open **Developer → Local Server**, select the model, go to the **Inference** tab, and turn off the thinking/reasoning setting. If you leave it on, the app still works: it notices the thinking and gives the model extra room (`THINKING_BUDGET`), but replies are much slower. For Gemma models, set `DISABLE_THINKING=false`.

## 4. Demo

The **Customer Chat** tab has three one-click scenarios:

| Scenario | What it shows |
| --- | --- |
| **A. Family SUV, test drive + financing** | Maria mentions allergies and a dog early on. Later, the Inventory Agent recommends SUVs with leather seats and cargo room without being reminded. She books Saturday morning, then the Finance Agent estimates her payment with $3,000 down and lists the documents to bring |
| **B. Sedan to truck** | Jake changes his mind mid-chat. The agents switch, and memory updates the body type and budget and records the change |
| **C. Guardrails + handoff** | Alex asks for 40% off (refused, best price offered), pastes an SSN (masked before anything is stored), asks for guaranteed approval (the Finance Agent refuses and hands off to the finance manager), then asks for a manager (human handoff) |

The **Dealer Dashboard** tab shows:
- leads with scores, upcoming test drives, and KPIs
- the live memory pack, including a "see exactly what is sent to the LLM" view
- the agent activity log (every routing decision, tool call, guardrail check and timing)
- predictive insights from 1,000 past leads

**Reset demo** clears all conversations and rebuilds the data.

## 5. Tests

```bash
python3 tests/test_scenarios.py              # mock mode, no LLM needed
python3 tests/test_scenarios.py --fake-llm   # LLM code path against a bundled fake LM Studio
python3 tests/test_scenarios.py --llm        # your real LM Studio
```

The tests play all three scenarios and print pass/fail for routing accuracy, no invented numbers, memory kept, scheduling, guardrails and handoff, plus the average response time. The fake LM Studio misbehaves on purpose (it invents a $9,999 price and promises "guaranteed approval") to prove the guardrail catches it.

## 6. Project structure

```
autoassist/
├── app.py                  FastAPI server + API endpoints
├── config.py               settings (.env)
├── check_lmstudio.py       tests the LM Studio connection
├── agents/                 plug-in agents (one file each, auto-discovered)
│   ├── lead_agent.py
│   ├── inventory_agent.py
│   ├── scheduling_agent.py
│   └── finance_agent.py
├── core/
│   ├── orchestrator.py     Concierge: routing, turn pipeline, handoff
│   ├── memory.py           memory pack: facts, personal notes, summary
│   ├── guardrail.py        input masking + output checks
│   ├── tools.py            search, pricing, lead scoring, calendar
│   ├── llm.py              LM Studio client (JSON schema + streaming)
│   ├── db.py               SQLite mock CRM
│   ├── agent_base.py       Agent base class
│   └── scenarios.py        the 3 demo scripts
├── data/generate.py        fake data generator (seed 42)
├── static/                 index.html, style.css, app.js
├── tests/                  test_scenarios.py, fake_lmstudio.py
├── ARCHITECTURE.md
└── requirements.txt
```

## 7. Adding an agent (e.g. Trade-in Appraisal)

`agents/finance_agent.py` is a complete example. A new agent is one file, for example `agents/tradein_agent.py`:

```python
from core.agent_base import Agent, AgentResult

class TradeInAgent(Agent):
    order = 5
    name = "tradein"
    label = "Trade-in Agent"
    description = "Gives a rough trade-in value range and explains the in-person appraisal."
    keywords = {r"\btrade[- ]?in value\b|\bwhat'?s my car worth\b": 4}
    system_prompt = "You are the Trade-in Agent... (short role prompt)"

    async def act(self, ctx):
        # call your tools here (e.g. a payment calculator), then:
        return AgentResult(tool_results={...}, instructions="...", mock_reply="...")

AGENT = TradeInAgent()
```

Restart the app. The orchestrator picks up the new agent automatically, adds it to the keyword router and the LLM router, and the UI shows it in the flow panel.

## 8. Troubleshooting

| Problem | Fix |
| --- | --- |
| Header says "LM Studio not running" | Start the server in LM Studio's Developer tab, check `LMSTUDIO_BASE_URL` in `.env`, then run `python3 check_lmstudio.py` |
| Header says "(not found!)" after the model name | `LMSTUDIO_MODEL` in `.env` doesn't match LM Studio's API Model Identifier |
| Replies are canned or the dashboard log says "Reply written (fallback)" | The model probably spent its tokens thinking. See "About thinking" in section 3 |
| Replies are slow | Use a smaller model (7–9B, Q4), keep it loaded, and close other GPU apps. Replies are capped at 300 tokens |
| Replies cut off early or ignore facts | Raise the model's context length to 8192 or more |
| Model answers in odd formats | Pick a model with tool/JSON support (hammer icon). Invalid JSON is retried once, then the app falls back to safe defaults |
| Port 8000 is busy | Set `PORT=8001` in `.env` |
| `command not found: python` | On a Mac, use `python3` |
| `pip: command not found` | Activate the virtual environment first (`source .venv/bin/activate`) or use `python3 -m pip` |

## Notes and limits

- All data is synthetic. Names come from the Faker library; no real customer data is used.
- Lead scoring uses a naive Bayes model trained on 1,000 synthetic past leads.
- Payment estimates use the standard loan formula with fictional lender rates. They exclude taxes and fees, and are labeled as estimates, not offers of credit.
- The guardrail is rules-based for speed. It masks SSNs and card numbers, blocks approval promises and discounts over 5%, and removes any dollar amount not produced by a tool.
- This is a class prototype, not legal or compliance advice.
