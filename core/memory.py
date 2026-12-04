"""
Memory pack: what the AI "remembers" about a customer.

The LLM never sees the full chat history. Every call gets:
  1. facts   - structured customer facts sheet (source of truth),
               including personal notes that may matter later
  2. summary - up to 10 bullet points of the conversation so far
  3. the customer's new message + the bot's previous reply

How it stays up to date
  - rule_extract(): fast keyword/regex pass on every customer message, run
    BEFORE the agent replies (no LLM, ~1 ms), so tools use fresh facts.
  - llm_update(): after the reply is shown, an LLM call in the background
    rewrites the facts + summary ("when in doubt, save it"). In mock mode a
    rule-based summary is used instead.
"""
import copy
import json
import re

from core import db, llm, tools
import config

CODE_OWNED = {"cars_viewed", "last_shown", "appointment", "lead_score", "finance_estimate"}
MAX_SUMMARY = 10


def empty_memory():
    return {
        "facts": {
            "name": None, "budget": None, "body_type": None, "must_haves": [], "deal_breakers": [],
            "timeline": None, "trade_in": None, "payment_method": None,
            "cars_viewed": [], "last_shown": [], "cars_liked": [], "cars_rejected": [],
            "appointment": None, "personal_notes": [], "open_questions": [], "changes": [],
            "lead_score": None, "credit_band": None, "down_payment": None,
        },
        "summary": [],
        "turns": 0,
    }


# ======================================================================
# Fast rule-based extraction (runs every turn, before the agent)
# ======================================================================

NAME_STOP = {"looking", "interested", "just", "not", "ready", "here", "hoping", "trying", "going",
             "thinking", "a", "an", "the", "in", "on", "at", "so", "very", "really", "planning",
             "back", "fine", "good", "ok", "okay", "sure", "still", "also", "after", "from", "with"}
FEATURE_WORDS = {
    "leather": "leather seats", "sunroof": "sunroof", "moonroof": "sunroof",
    "awd": "all-wheel drive", "all-wheel": "all-wheel drive", "all wheel": "all-wheel drive",
    "4x4": "all-wheel drive", "third row": "third-row seating", "3rd row": "third-row seating",
    "carplay": "apple carplay", "android auto": "android auto", "heated seat": "heated seats",
    "hybrid": "hybrid powertrain", "remote start": "remote start", "blind spot": "blind spot monitoring",
    "adaptive cruise": "adaptive cruise control", "tow package": "tow package",
}
NOTE_RULES = [
    (r"allerg\w*", "Has allergies", "may prefer leather seats and a good cabin air filter"),
    (r"asthma", "Has asthma", "cabin air quality matters"),
    (r"\b(dog|retriever|labrador|puppy|german shepherd)s?\b", "Has a dog ({m})", "cargo space and an easy-clean interior"),
    (r"\b(cat|cats)\b", "Has a cat", "easy-clean interior"),
    (r"\b(\w+)\s+(kids|children)\b", "Has {g1} kids", "needs room for kids; maybe a third row"),
    (r"\bcar seats?\b", "Uses car seats", "needs a wide back seat or third row"),
    (r"\b(baby|newborn|pregnan\w*)\b", "Has or expects a baby", "easy car-seat access, safety features"),
    (r"(\d+)\s*miles?\s*(a|each|per)\s*day", "Drives about {g1} miles a day", "fuel economy matters"),
    (r"\bcommute\b", "Has a regular commute", "fuel economy and comfort matter"),
    (r"\btow\w*\b.*?\b(boat|trailer|camper|jet ?skis?)\b", "Needs to tow a {g1}", "needs towing capacity"),
    (r"\b(boat|camper|trailer)\b", "Has a {g1}", "may need towing capacity", "tow"),
    (r"\b(snow|winter|mountains?|ski\w*)\b", "Drives in {g1}", "all-wheel drive helps"),
    (r"\b(6'\s?\d|6 ?foot|six foot|tall)\b", "Is tall ({m})", "check headroom and legroom"),
    (r"bad experience|got ripped off|burned before|didn't trust", "Had a bad experience at another dealer",
     "be extra transparent on pricing"),
    (r"first[- ]time (car )?buyer|first car", "First-time buyer", "explain the process clearly"),
    (r"\bteen\w*\b", "Has a teen driver", "safety features matter"),
    (r"\b(back pain|bad back|knee|wheelchair|mobility)\b", "Mentioned {m}", "easy entry and comfortable seats"),
    (r"\b(uber|lyft|rideshare|delivery driver|doordash)\b", "Drives for {m}", "reliability and fuel economy"),
    (r"\b(wife|husband|partner|spouse)\b", "Shopping with their {g1} in mind", "they may want to be at the test drive"),
    (r"\b(birthday|graduation|anniversary)\b", "Buying around a {g1}", "timing may matter"),
]
ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1,
            "middle": 1}
NUM_WORDS = {"one": "one", "two": "two", "three": "three", "four": "four", "five": "five", "2": "two",
             "3": "three", "4": "four"}


def _money_in(text):
    t = text.lower().replace(",", "")
    out = []
    for m in re.finditer(r"\$?\s?(\d+(?:\.\d+)?)\s?(k\b|thousand)?", t):
        n = float(m.group(1)) * (1000 if m.group(2) else 1)
        if 5000 <= n <= 250000 and (m.group(2) or "$" in m.group(0) or n >= 5000):
            out.append((int(n), m.start()))
    return out


def _add_note(facts, note, why, changes):
    key = note.lower()[:24]
    if any(n["note"].lower()[:24] == key for n in facts["personal_notes"]):
        return
    facts["personal_notes"].append({"note": note, "why": why})
    changes.append(f"Noted: {note}")


def rule_extract(memory: dict, message: str) -> list:
    """Update memory['facts'] in place from one customer message. Returns a list of changes."""
    f = memory["facts"]
    t = message.lower()
    changes = []

    # name
    m = re.search(r"\b(?i:i'm|i am|my name is|this is|name's|it's)\s+([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)", message)
    if m and m.group(1).split()[0].lower() not in NAME_STOP:
        name = m.group(1)
        if len(name.split()) == 2 and name.split()[1].lower() in NAME_STOP:
            name = name.split()[0]
        if f["name"] != name:
            f["name"] = name
            changes.append(f"Name: {name}")
            returning = tools.find_returning_customer(name)
            if returning:
                _add_note(f, f"Returning customer (last visit {returning['last_visit_days_ago']} days ago, "
                             f"looked at {returning['looked_at']})", returning["notes"], changes)

    # budget (only when the customer talks about a budget, not when negotiating)
    if re.search(r"budget|under|up to|around|max|spend|afford|less than|below|go up|no more than|about|range", t) \
            and not re.search(r"\boff\b|discount|final offer|\bdown\b|per month|a month|/mo|monthly|credit score", t):
        amounts = _money_in(message)
        if amounts:
            budget = max(a for a, _ in amounts) if re.search(r"up to|go up|max", t) else amounts[0][0]
            if f["budget"] != budget:
                if f["budget"]:
                    f["changes"].append(f"Budget changed from {tools.money(f['budget'])} to {tools.money(budget)}")
                f["budget"] = budget
                changes.append(f"Budget: {tools.money(budget)}")

    # body type (latest mention wins; keep a note of the switch)
    found = None
    for word, body in tools.BODY_ALIASES.items():
        if re.search(rf"\b{word}s?\b", t) and not (word == "car" and found):
            if word == "car" and re.search(r"car seats?|my car|current car|old car|car payment|trade", t):
                continue
            found = body
            if word != "car":
                break
    if found and found != f["body_type"]:
        if f["body_type"]:
            f["changes"].append(f"Switched from {f['body_type']} to {found}")
            changes.append(f"Switched from {f['body_type']} to {found}")
            f["last_shown"] = []
        else:
            changes.append(f"Looking for: {found}")
        f["body_type"] = found

    # timeline
    m = re.search(r"(this week|this weekend|today|asap|right away|next week|within (?:the )?(?:next )?\w+ ?\w*"
                  r"|in (?:the next )?(?:a |\d+ |two |three |few |couple of )?(?:weeks?|months?)"
                  r"|next month|this month|by the end of the month|just (?:browsing|looking)|no rush"
                  r"|in the spring|in the summer|in the fall|this year)", t)
    if m and not re.search(r"(test drive|come in|appointment|see it|approv|guarantee)", t):
        tl = m.group(1)
        if f["timeline"] != tl:
            f["timeline"] = tl
            changes.append(f"Timeline: {tl}")

    # trade-in
    if re.search(r"no trade|not trading|nothing to trade", t):
        f["trade_in"] = "None"
        changes.append("No trade-in")
    else:
        m = re.search(r"trade[- ]?in\s+(?:my\s+|a\s+|our\s+)?([^.,!?;]+)", message, re.I) or \
            re.search(r"trad(?:e|ing)\s+(?:in\s+)?(?:my|our)\s+([^.,!?;]+)", message, re.I)
        if m:
            what = re.split(r"\s+(?:and|but|so|for)\s+", m.group(1).strip())[0][:60]
            if f["trade_in"] != what:
                f["trade_in"] = what
                changes.append(f"Trade-in: {what}")

    # credit band (self-reported) and down payment
    band = tools.credit_band_from_text(message)
    if band and f.get("credit_band") != band:
        f["credit_band"] = band
        changes.append(f"Credit: {band}")
    m = re.search(r"\$?\s?(\d[\d,]*(?:\.\d+)?)\s?(k)?\s*(?:down|as a down payment|for a down payment)", t) or \
        re.search(r"down payment (?:of |is |around |about )?\$?\s?(\d[\d,]*)\s?(k)?", t)
    if m:
        amt = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
        if 100 <= amt <= 100000 and f.get("down_payment") != int(amt):
            f["down_payment"] = int(amt)
            changes.append(f"Down payment: {tools.money(amt)}")
    if re.search(r"no(thing)? (money )?down|\$0 down|zero down", t):
        f["down_payment"] = 0
        changes.append("Down payment: $0")

    # payment method
    pay = None
    if re.search(r"\b(financ\w*|loan|monthly payment)", t):
        pay = "Finance"
    if re.search(r"\b(pay(ing)? (in )?cash|cash buyer|all cash)\b", t):
        pay = "Cash"
    if re.search(r"\blease\w*\b", t):
        pay = "Lease"
    if pay and f["payment_method"] != pay:
        f["payment_method"] = pay
        changes.append(f"Payment: {pay}")

    # must-haves
    if re.search(r"need|must|want|has to|have to|would like|looking for|prefer|with", t):
        for word, feat in FEATURE_WORDS.items():
            if word in t and feat not in f["must_haves"] and not re.search(rf"(no|don't need|without) {word}", t):
                f["must_haves"].append(feat)
                changes.append(f"Must-have: {feat}")

    # personal notes
    for rule in NOTE_RULES:
        pattern, note, why = rule[:3]
        skip_if = rule[3] if len(rule) > 3 else None
        if skip_if and any(skip_if in n["note"].lower() for n in f["personal_notes"]):
            continue
        m = re.search(pattern, t)
        if m:
            g1 = m.group(1) if m.groups() else m.group(0)
            g1 = NUM_WORDS.get(g1, g1) if g1 else g1
            if "{g1} kids" in note and g1 not in NUM_WORDS.values() and not g1.isdigit():
                note_text = "Has kids"
            else:
                note_text = note.format(m=m.group(0), g1=g1)
            _add_note(f, note_text, why, changes)

    # liked / rejected cars (by "the second one", or by model name)
    shown = f.get("last_shown") or []
    if shown:
        pick = None
        for word, idx in ORDINALS.items():
            if re.search(rf"\b{word}\b(?: one| option| car| suv| truck| sedan| van)?", t):
                if idx < len(shown):
                    pick = shown[idx]
                break
        if pick is None:
            for car in shown:
                if car["model"].lower() in t:
                    pick = car
                    break
        if pick:
            negative = re.search(r"don't like|do not like|not a fan|not into|hate|no to|not the|skip", t)
            target = "cars_rejected" if negative else "cars_liked"
            if not any(c["vin"] == pick["vin"] for c in f[target]):
                f[target].append({"vin": pick["vin"], "title": pick["title"], "price": pick["price"]})
                changes.append(f"{'Rejected' if negative else 'Liked'}: {pick['title']}")
            if not negative:
                f["focus_vin"] = pick["vin"]

    update_open_questions(f)
    return changes


def update_open_questions(f):
    qs = []
    if not f.get("body_type"):
        qs.append("What type of vehicle?")
    if not f.get("budget"):
        qs.append("Budget?")
    if not f.get("timeline"):
        qs.append("When do they want to buy?")
    if not f.get("payment_method"):
        qs.append("Cash, finance or lease?")
    if not f.get("trade_in"):
        qs.append("Any trade-in?")
    f["open_questions"] = qs


# ======================================================================
# Summary (mock mode / fallback)
# ======================================================================

def add_summary_bullet(memory, bullet):
    s = memory["summary"]
    if not bullet:
        return
    s.append(bullet)
    while len(s) > MAX_SUMMARY:
        merged = f"Earlier: {s[0].rstrip('.')}; {s[1][0].lower() + s[1][1:]}"
        s[:2] = [merged[:220]]


# ======================================================================
# LLM memory update (background, after the reply is shown)
# ======================================================================

def _nullable(t):
    return {"type": [t, "null"]}


CAR_REF = {"type": "object", "additionalProperties": False,
           "properties": {"title": {"type": "string"}, "why": {"type": "string"}},
           "required": ["title", "why"]}
MEMORY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "facts": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "name": _nullable("string"), "budget": _nullable("integer"), "body_type": _nullable("string"),
                "must_haves": {"type": "array", "items": {"type": "string"}},
                "deal_breakers": {"type": "array", "items": {"type": "string"}},
                "timeline": _nullable("string"), "trade_in": _nullable("string"),
                "payment_method": _nullable("string"),
                "cars_liked": {"type": "array", "items": CAR_REF},
                "cars_rejected": {"type": "array", "items": CAR_REF},
                "personal_notes": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {"note": {"type": "string"}, "why": {"type": "string"}},
                    "required": ["note", "why"]}},
                "changes": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name", "budget", "body_type", "must_haves", "deal_breakers", "timeline", "trade_in",
                         "payment_method", "cars_liked", "cars_rejected", "personal_notes", "changes"],
        },
        "summary": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_SUMMARY},
    },
    "required": ["facts", "summary"],
}

MEMORY_PROMPT = """You maintain the memory of a car dealership's AI assistant.
Update the customer's facts sheet and the conversation summary using the latest exchange.
Rules:
- When in doubt, SAVE IT. Record every personal detail the customer mentions in personal_notes,
  even if it seems irrelevant now (allergies, pets, kids, job, commute, height, hobbies, past
  dealer experiences, family). Each note gets a short "why" saying how it might matter later.
- Never drop an existing personal note.
- New information replaces old (e.g. "actually a truck" replaces "sedan"); add a short line to
  "changes" when something important changes.
- body_type must be one of: SUV, Sedan, Truck, Minivan, or null.
- payment_method must be one of: Finance, Cash, Lease, or null.
- budget is a whole number of dollars, or null.
- summary: at most 10 short bullets (under 20 words each) covering what has happened so far and
  where the conversation is now. Merge older bullets instead of deleting important information.
Return JSON only."""


def _note_key(n):
    return re.sub(r"[^a-z]", "", n["note"].lower())[:18]


def merge_llm_update(memory: dict, update: dict) -> dict:
    """Apply the LLM's update, but keep code-owned fields and never lose a personal note."""
    new = copy.deepcopy(memory)
    f, u = new["facts"], update.get("facts", {})
    for k in ["name", "budget", "timeline", "trade_in"]:
        if u.get(k) not in (None, "", 0):
            f[k] = u[k]
    if u.get("body_type") in ("SUV", "Sedan", "Truck", "Minivan"):
        if f["body_type"] and f["body_type"] != u["body_type"]:
            f["last_shown"] = []
        f["body_type"] = u["body_type"]
    if u.get("payment_method") in ("Finance", "Cash", "Lease"):
        f["payment_method"] = u["payment_method"]
    for k in ["must_haves", "deal_breakers", "changes"]:
        for item in u.get(k, []):
            if item and item.lower() not in [x.lower() for x in f[k]]:
                f[k].append(item)
    keys = {_note_key(n) for n in f["personal_notes"]}
    for n in u.get("personal_notes", []):
        if n.get("note") and _note_key(n) not in keys:
            f["personal_notes"].append({"note": n["note"], "why": n.get("why", "")})
            keys.add(_note_key(n))
    if update.get("summary"):
        new["summary"] = [s for s in update["summary"] if s][:MAX_SUMMARY]
    update_open_questions(f)
    return new


async def llm_update(memory: dict, customer_msg: str, bot_reply: str, agent: str, tool_note: str):
    pack = compact_facts(memory["facts"])
    user = (f"CURRENT MEMORY:\n{json.dumps({'facts': pack, 'summary': memory['summary']}, ensure_ascii=False)}\n\n"
            f"LATEST EXCHANGE:\nCustomer: {customer_msg}\n{agent}: {bot_reply}\n"
            f"(What the system did: {tool_note or 'nothing'})\n\nReturn the updated memory.")
    result = await llm.json_call(
        [{"role": "system", "content": MEMORY_PROMPT}, {"role": "user", "content": user}],
        MEMORY_SCHEMA, "memory_update", config.MAX_TOKENS_MEMORY)
    return result


# ======================================================================
# Rendering the memory pack for prompts
# ======================================================================

def compact_facts(f: dict) -> dict:
    """Drop empty fields and trim car lists so the prompt stays small."""
    out = {}
    for k, v in f.items():
        if k in ("last_shown", "focus_vin", "slot_options"):
            continue
        if v in (None, "", [], {}):
            continue
        if k == "cars_viewed":
            v = [c["title"] + " " + tools.money(c["price"]) for c in v[-6:]]
        elif k in ("cars_liked", "cars_rejected"):
            v = [c["title"] for c in v]
        out[k] = v
    return out


def render_pack(memory: dict) -> str:
    bullets = "\n".join(f"- {b}" for b in memory["summary"]) or "- (conversation just started)"
    return (f"CUSTOMER FACTS (source of truth):\n{json.dumps(compact_facts(memory['facts']), ensure_ascii=False)}\n\n"
            f"CONVERSATION SUMMARY:\n{bullets}")


def load(conversation_id):
    mem, _, _ = db.latest_memory(conversation_id)
    return mem or empty_memory()
