# AutoAssist architecture

## The big picture

```mermaid
flowchart LR
    C([Customer<br/>web chat]) -->|message| GI[Guardrail: input<br/>mask SSN / card numbers]
    GI --> MR[Memory: rule pass<br/>update facts sheet]
    MR --> O{Concierge<br/>orchestrator}
    O -->|keywords or LLM router| L[Lead Agent]
    O --> I[Inventory Agent]
    O --> S[Scheduling Agent]
    O --> F[Finance Agent]
    O -->|asks for a person / upset| H[Human handoff<br/>Sales Manager]
    L & I & S & F --> T[(Python tools<br/>+ SQLite CRM)]
    L & I & S & F -->|tool results + instructions| W[Reply writer<br/>LM Studio or mock]
    W --> GO[Guardrail: output<br/>sentence by sentence]
    GO -->|streamed reply + cards| C
    GO --> BG[Memory: LLM update<br/>in the background]
    BG --> MP[(Memory pack<br/>facts · notes · summary)]
    MP -. next turn .-> MR
```

**Core rule:** the LLM decides and talks; Python tools compute. Every vehicle, price, discount, score, time slot, APR and monthly payment comes from `core/tools.py` and the SQLite database. The output guardrail removes any dollar amount a tool did not produce.

## One customer message, step by step

| # | Step | Where | LLM call? |
| --- | --- | --- | --- |
| 1 | Mask SSNs and card numbers before anything is stored | `guardrail.mask_input` | No |
| 2 | Fast fact extraction (budget, body type, name, personal notes…) | `memory.rule_extract` | No |
| 3 | Route: handoff check → keyword scores → LLM router only if unclear | `orchestrator.route` | Only if unclear |
| 4 | Specialist runs its tools and returns tool results + instructions | `agents/*.py` | No |
| 5 | Reply written from memory pack + tool results, streamed | `orchestrator._llm_stream` | Yes (one) |
| 6 | Each sentence passes the output guardrail before it is shown | `guardrail.check_sentence` | No |
| 7 | Save message, lead score, memory version, activity log | `db.py` | No |
| 8 | Rewrite facts + summary in the background (customer doesn't wait) | `memory.llm_update` | Yes (background) |

A typical turn makes **one LLM call** that the customer waits for. Routing usually uses keywords, and the memory update runs after the reply is shown.

## Memory pack (instead of full chat history)

Every LLM call gets the memory pack, not the full chat:

```
CUSTOMER FACTS (source of truth):
{"name": "Maria", "budget": 35000, "body_type": "SUV", "timeline": "within the next month",
 "trade_in": "2015 Honda Civic", "payment_method": "Finance",
 "personal_notes": [{"note": "Has allergies", "why": "may prefer leather seats and a good cabin air filter"},
                    {"note": "Has a dog (retriever)", "why": "cargo space and an easy-clean interior"}], ...}

CONVERSATION SUMMARY:
- Learned: Name Maria; Budget $35,000; Looking for SUV.
- Showed 3 SUVs: ...

YOUR PREVIOUS REPLY: ...
CUSTOMER'S NEW MESSAGE: ...
```

- **Facts sheet:** the source of truth. New information replaces old ("actually, a truck"), and the change is recorded.
- **Personal notes:** anything personal, saved even when it isn't relevant yet, with a "why it might matter" hint. The rule for the LLM updater is *when in doubt, save it*, and the merge step never deletes a note.
- **Summary:** at most 10 bullets; older bullets get merged, not dropped.
- **Code-owned fields** (`cars_viewed`, `appointment`, `offers`, `lead_score`) are written only by tools, never by the LLM.
- The full raw chat and every memory version are stored in SQLite for the dashboard. They are not sent to the LLM.

## Plug-in agents

`agents/__init__.py` imports every module in `agents/` that defines `AGENT`. Each agent declares:

- `name`, `label`, `order`: identity and UI order
- `description`: used by the LLM router
- `keywords`: `{regex: weight}` for the fast keyword router
- `system_prompt`: a short role prompt
- `act(ctx)`: calls tools, returns `AgentResult(tool_results, instructions, mock_reply, cards, appointment, summary_note, handoff)`

`mock_reply` makes every agent work with no LLM, so the demo can't fail if LM Studio is down. It is also used as a fallback if the LLM errors or its reply is blocked.

## Data (SQLite mock CRM)

| Table | Source | Used for |
| --- | --- | --- |
| `inventory` (300) | generated | search, pricing (`list_price`, `floor_price`, `days_on_lot`) |
| `staff`, `calendar` (5 reps × 14 days × 9 slots) | generated | scheduling |
| `leads_history` (1,000) | generated with planted patterns | training the lead score, dashboard insights |
| `customers` (5) | generated | recognizing returning customers |
| `lenders` (5) | generated (fixed fictional rates) | payment estimates |
| `conversations`, `messages`, `memory_versions`, `leads`, `appointments`, `activity_log` | written live | dashboard and audit trail |

## Finance estimates

`finance_estimate`: amount financed = price (our offer if one was made, otherwise list) − down payment. For each term (48/60/72 months), it picks the lowest APR among lenders that serve the customer's self-reported credit range (`lenders` table; the manufacturer promo applies to new cars only), then uses the loan formula: payment = P × r / (1 − (1 + r)^−n), with r = APR ÷ 12. Credit range unknown → assume Good and say so. Requests to apply or be approved → hand off to the finance manager. No credit pull, no SSN, no approval promises.

## Pricing guardrails

`recommend_price`: discount = 5% × (days on lot ÷ 90), between 1% and 5%, never below `floor_price`. A customer asking for more gets a polite refusal, the best price, and an offer to bring in the sales manager.
