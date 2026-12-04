"""
Tools: plain Python functions the agents call.

Rule: every number the customer sees (price, discount, score, time slot)
comes from here, never from the LLM.
"""
import math
import re
from datetime import date, timedelta

import config
from core import db

# ======================================================================
# Formatting
# ======================================================================

def money(n) -> str:
    return f"${int(round(n)):,}"


def vehicle_title(v) -> str:
    return f"{v['year']} {v['make']} {v['model']} {v['trim']}"


def hour_label(h: int) -> str:
    suffix = "am" if h < 12 else "pm"
    return f"{(h - 1) % 12 + 1}:00 {suffix}"


def day_label(d: str) -> str:
    dd = date.fromisoformat(d)
    today = date.today()
    if dd == today:
        prefix = "Today"
    elif dd == today + timedelta(days=1):
        prefix = "Tomorrow"
    else:
        prefix = dd.strftime("%A")
    return f"{prefix}, {dd.strftime('%b')} {dd.day}"


# ======================================================================
# Personal-note tags: turn free-text notes into things the search can use
# ======================================================================

NOTE_TAGS = {
    "allergies": ["allerg", "asthma", "pollen", "dust"],
    "pet": ["dog", "retriever", "puppy", "pet", "lab ", "labrador", "shepherd", "cat"],
    "kids": ["kid", "child", "children", "car seat", "baby", "toddler", "son", "daughter", "family of"],
    "commute": ["commute", "highway", "miles a day", "miles each day", "long drive", "gas mileage", "fuel"],
    "towing": ["tow", "boat", "trailer", "camper", "hauling"],
    "snow": ["snow", "winter", "ice", "mountain", "ski"],
    "tall": ["tall", "6'", "6 foot", "headroom"],
}


def note_tags(facts: dict) -> set:
    text = " ".join(
        [n.get("note", "") + " " + n.get("why", "") for n in facts.get("personal_notes", [])]
        + facts.get("must_haves", [])
    ).lower()
    return {tag for tag, words in NOTE_TAGS.items() if any(w in text for w in words)}


# ======================================================================
# Inventory search + ranking
# ======================================================================

BODY_ALIASES = {
    "suv": "SUV", "crossover": "SUV", "sedan": "Sedan", "car": "Sedan",
    "truck": "Truck", "pickup": "Truck", "minivan": "Minivan", "van": "Minivan",
}


def search_inventory(facts: dict, limit: int = 3, exclude_vins=()):
    """Filter by body type and budget, then rank by how well each car fits
    the customer's needs and personal notes. Returns (top_vehicles, debug_info)."""
    body = facts.get("body_type")
    budget = facts.get("budget")
    tags = note_tags(facts)
    must = [m.lower() for m in facts.get("must_haves", [])]
    rejected = {c.get("vin") for c in facts.get("cars_rejected", [])}

    sql = "SELECT * FROM inventory WHERE status='Available'"
    params = []
    if body:
        sql += " AND body_type=?"
        params.append(body)
    cars = db.q(sql, params)
    cars = [c for c in cars if c["vin"] not in rejected and c["vin"] not in exclude_vins]

    stretched = False
    if budget:
        within = [c for c in cars if c["list_price"] <= budget]
        if len(within) < limit:  # allow up to 5% over budget if very few match
            within = [c for c in cars if c["list_price"] <= budget * 1.05]
            stretched = True
        cars = within
    if "towing" in tags:
        towers = [c for c in cars if c["tow_lbs"] >= 5000 or "Tow package" in c["features"]]
        cars = towers or cars

    scored = []
    for c in cars:
        score, reasons = 0.0, []
        feats = c["features"].lower()
        if "allergies" in tags:
            if "leather seats" in feats:
                score += 3; reasons.append("leather seats (easier with allergies)")
            if "cabin air filter" in feats:
                score += 2; reasons.append("premium cabin air filter")
        if "pet" in tags:
            if c["cargo_cuft"] >= 37:
                score += 2; reasons.append(f"{c['cargo_cuft']} cu ft of cargo room for the dog")
            if "all-weather floor mats" in feats:
                score += 1; reasons.append("all-weather mats")
        if "kids" in tags:
            if c["seats"] >= 7:
                score += 3; reasons.append(f"{c['seats']} seats with a third row")
            elif "power liftgate" in feats:
                score += 0.5; reasons.append("power liftgate")
        if "commute" in tags:
            score += max(0, (c["mpg"] - 25)) / 3
            if c["mpg"] >= 30:
                reasons.append(f"{c['mpg']} MPG for the commute")
            if "adaptive cruise control" in feats:
                score += 1; reasons.append("adaptive cruise control")
        if "towing" in tags and c["tow_lbs"]:
            score += c["tow_lbs"] / 4000
            reasons.append(f"tows up to {c['tow_lbs']:,} lbs")
        if "snow" in tags and "all-wheel drive" in feats:
            score += 2; reasons.append("all-wheel drive")
        for m in must:
            if m and m in feats:
                score += 2; reasons.append(m)
        if budget:  # use the budget well, but cheaper is a bit better
            score += 1.5 * (1 - abs(budget * 0.9 - c["list_price"]) / budget)
        if c["condition"] in ("New", "CPO"):
            score += 0.5
        score += 0.2 * c["year"] / 2027
        if not reasons:
            reasons.append(f"{c['condition'].lower()}, {c['mileage']:,} miles, {c['mpg']} MPG")
        scored.append((score, c, reasons))

    scored.sort(key=lambda t: -t[0])
    # Prefer variety: no two identical make/model in the top picks.
    picks, seen = [], set()
    for score, c, reasons in scored:
        key = (c["make"], c["model"])
        if key in seen:
            continue
        seen.add(key)
        picks.append(dict(c, reasons=reasons[:3], fit_score=round(score, 2)))
        if len(picks) == limit:
            break
    return picks, {"matched": len(cars), "body_type": body, "budget": budget,
                   "tags": sorted(tags), "stretched_budget": stretched}


def vehicle_card(v: dict) -> dict:
    return {
        "vin": v["vin"], "stock_no": v["stock_no"], "title": vehicle_title(v),
        "year": v["year"], "make": v["make"], "model": v["model"], "trim": v["trim"],
        "condition": v["condition"], "mileage": v["mileage"], "mpg": v["mpg"],
        "color": v["color"], "body_type": v["body_type"],
        "price": v["list_price"], "price_label": money(v["list_price"]),
        "reason": "; ".join(v.get("reasons", [])),
    }


def get_vehicle(vin):
    return db.q1("SELECT * FROM inventory WHERE vin=?", (vin,))


# ======================================================================
# Pricing
# ======================================================================

def recommend_price(v: dict) -> dict:
    """Discount grows with days on the lot, capped at MAX_DISCOUNT_PCT and never below floor."""
    max_pct = config.MAX_DISCOUNT_PCT
    pct = max(1.0, min(max_pct, max_pct * v["days_on_lot"] / 90))
    offer = v["list_price"] * (1 - pct / 100)
    offer = max(v["floor_price"], int(math.floor(offer / 100.0) * 100 - 1))
    real_pct = round(100 * (v["list_price"] - offer) / v["list_price"], 1)
    return {"vin": v["vin"], "vehicle": vehicle_title(v), "list_price": v["list_price"],
            "offer_price": offer, "discount_pct": real_pct, "savings": v["list_price"] - offer,
            "days_on_lot": v["days_on_lot"]}


def parse_discount_request(text: str, list_price: int):
    """Return the price the customer is asking for, or None."""
    t = text.lower().replace(",", "")
    m = re.search(r"(\d{1,2})\s*%\s*(off|discount)?", t)
    if m:
        return int(list_price * (1 - int(m.group(1)) / 100))
    m = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*(k|000)?\s*off", t)
    if m:
        amt = float(m.group(1)) * (1000 if m.group(2) == "k" else 1)
        if amt < 1000 and not m.group(2):
            amt *= 1000 if amt < 100 else 1
        return int(list_price - amt)
    m = re.search(r"(?:for|at|pay)\s*\$?\s*(\d+(?:\.\d+)?)\s*(k)?\b", t)
    if m:
        amt = float(m.group(1)) * (1000 if m.group(2) else 1)
        if amt > 1000:
            return int(amt)
    if "half" in t and "price" in t:
        return list_price // 2
    return None


# ======================================================================
# Lead scoring, learned from leads_history (naive Bayes log-odds)
# ======================================================================

_model = None
FEATURES = ["timeline", "budget_known", "has_trade_in", "payment_method", "test_drive_taken"]


def _train():
    rows = db.q("SELECT * FROM leads_history")
    pos = [r for r in rows if r["converted"]]
    neg = [r for r in rows if not r["converted"]]
    prior = math.log(len(pos) / len(neg))
    weights = {}
    for f in FEATURES:
        values = {r[f] for r in rows}
        for v in values:
            p = (sum(1 for r in pos if r[f] == v) + 1) / (len(pos) + len(values))
            n = (sum(1 for r in neg if r[f] == v) + 1) / (len(neg) + len(values))
            weights[(f, v)] = math.log(p / n)
    return {"prior": prior, "weights": weights, "base_rate": len(pos) / len(rows), "n": len(rows)}


def lead_model():
    global _model
    if _model is None:
        _model = _train()
    return _model


def reset_model():
    global _model
    _model = None


def timeline_bucket(text):
    if not text:
        return None
    t = text.lower()
    if any(w in t for w in ["browsing", "just looking", "not sure", "no rush"]):
        return "Just browsing"
    if any(w in t for w in ["today", "asap", "this week", "right away", "now", "weekend", "few days"]):
        return "This week"
    if any(w in t for w in ["month", "30 days", "few weeks", "two weeks", "2 weeks", "soon"]):
        if re.search(r"(2|3|two|three|couple|few)\s*months", t):
            return "1-3 months"
        return "This month"
    if any(w in t for w in ["months", "summer", "spring", "fall", "winter", "year"]):
        return "1-3 months"
    return None


def score_lead(facts: dict) -> dict:
    """Score 0-100 + tier. Unknown answers are simply left out of the sum."""
    m = lead_model()
    z = m["prior"]
    factors = []

    def add(feature, value, label):
        nonlocal z
        w = m["weights"].get((feature, value))
        if w is not None:
            z += w
            factors.append({"factor": label, "weight": round(w, 2)})

    tb = timeline_bucket(facts.get("timeline"))
    if tb:
        add("timeline", tb, f"Timeline: {tb}")
    if facts.get("budget"):
        add("budget_known", 1, "Budget shared")
    if facts.get("trade_in"):
        add("has_trade_in", 1, "Has a trade-in")
    pay = (facts.get("payment_method") or "").capitalize()
    if pay in ("Finance", "Cash", "Lease"):
        add("payment_method", pay, f"Paying by {pay.lower()}")
    if facts.get("appointment"):
        add("test_drive_taken", 1, "Test drive booked")
    # engagement bonus: liked a specific car
    if facts.get("cars_liked"):
        z += 0.4
        factors.append({"factor": "Liked a specific car", "weight": 0.4})

    score = int(round(100 / (1 + math.exp(-z))))
    tier = "Hot" if score >= 65 else ("Warm" if score >= 40 else "Cold")
    return {"score": score, "tier": tier, "factors": factors}


# ======================================================================
# Scheduling
# ======================================================================

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_when(text: str, today: date = None):
    """Understand 'Saturday morning', 'tomorrow at 2pm', 'next Tuesday afternoon'.
    Returns (date_or_None, list_of_hours_or_None)."""
    today = today or date.today()
    t = text.lower()
    day = None
    if "today" in t:
        day = today
    elif "tomorrow" in t:
        day = today + timedelta(days=1)
    elif "weekend" in t:
        day = today + timedelta(days=(5 - today.weekday()) % 7)
    else:
        for i, name in enumerate(WEEKDAYS):
            if re.search(rf"\b{name[:3]}(?:{name[3:]})?\b", t):
                ahead = (i - today.weekday()) % 7
                if "next" in t and ahead == 0:
                    ahead = 7
                day = today + timedelta(days=ahead)
                break

    hours = None
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b", t) or \
        re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\b()", t)
    if m:
        h = int(m.group(1))
        ap = (m.group(3) or "").replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        if not ap and h < 8:
            h += 12  # "at 3" means 3pm at a dealership
        hours = [h]
    elif "morning" in t:
        hours = [9, 10, 11]
    elif "afternoon" in t:
        hours = [12, 13, 14, 15, 16]
    elif "evening" in t or "after work" in t:
        hours = [16, 17]
    elif "noon" in t or "lunch" in t:
        hours = [12]
    return day, hours


def find_slots(day: date = None, hours=None, limit: int = 3):
    sql = ("SELECT c.rep_id, c.slot_date, c.hour, s.name, s.title FROM calendar c "
           "JOIN staff s ON s.rep_id=c.rep_id WHERE c.is_booked=0 AND c.slot_date>=?")
    params = [date.today().isoformat()]
    if day:
        sql += " AND c.slot_date=?"
        params.append(day.isoformat())
    if hours:
        sql += f" AND c.hour IN ({','.join('?' * len(hours))})"
        params += hours
    sql += " ORDER BY c.slot_date, c.hour, (s.title='Sales Manager'), c.rep_id"
    rows = db.q(sql, params)
    # skip slots earlier today
    from datetime import datetime
    now = datetime.now()
    rows = [r for r in rows if not (r["slot_date"] == now.date().isoformat() and r["hour"] <= now.hour)]
    out, seen = [], set()
    for r in rows:
        key = (r["slot_date"], r["hour"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) == limit:
            break
    return out


def book_slot(conversation_id, customer_name, slot: dict, vehicle: dict = None, kind="Test drive"):
    db.x("UPDATE calendar SET is_booked=1 WHERE rep_id=? AND slot_date=? AND hour=?",
         (slot["rep_id"], slot["slot_date"], slot["hour"]))
    vtitle = vehicle_title(vehicle) if vehicle else None
    db.x("INSERT INTO appointments (conversation_id, customer_name, rep_id, rep_name, slot_date, hour, "
         "vehicle, vin, kind, created_at) VALUES (?,?,?,?,?,?,?,?,?,strftime('%s','now'))",
         (conversation_id, customer_name or "Guest", slot["rep_id"], slot["name"], slot["slot_date"],
          slot["hour"], vtitle, vehicle["vin"] if vehicle else None, kind))
    return {"kind": kind, "date": slot["slot_date"], "hour": slot["hour"],
            "when": f"{day_label(slot['slot_date'])} at {hour_label(slot['hour'])}",
            "rep": slot["name"], "rep_title": slot["title"], "vehicle": vtitle,
            "vin": vehicle["vin"] if vehicle else None,
            "confirmation": f"RB-{slot['slot_date'].replace('-', '')[4:]}{slot['hour']:02d}{slot['rep_id']}"}


# ======================================================================
# Returning customers
# ======================================================================

def find_returning_customer(name: str):
    if not name or len(name.split()) < 2:
        return None
    return db.q1("SELECT * FROM customers WHERE lower(name)=lower(?)", (name.strip(),))


# ======================================================================
# Financing (estimates only: never an approval)
# ======================================================================

CREDIT_BANDS = ["Excellent", "Good", "Fair", "Rebuilding"]
FINANCE_DISCLAIMER = ("Estimate only, not an offer of credit. Your actual APR depends on lender approval. "
                      "Taxes, title and fees are not included.")


def credit_band_from_text(text: str):
    """'good credit' -> Good, 'credit score around 680' -> Good. Returns None if not mentioned."""
    t = text.lower()
    m = re.search(r"(?:credit|fico)(?: score)?(?: is| of| around| about| ~)*\s*(\d{3})\b", t) or \
        re.search(r"\b(\d{3})\s*(?:credit|fico)", t)
    if m:
        score = int(m.group(1))
        if 300 <= score <= 850:
            return "Excellent" if score >= 720 else "Good" if score >= 660 else "Fair" if score >= 600 else "Rebuilding"
    m = re.search(r"\b(excellent|great|perfect|very good|good|decent|fair|okay|ok|average|not great|poor|bad|"
                  r"rebuilding|no|limited|thin)\s+credit", t) or \
        re.search(r"credit(?: score)?(?: is|'s)\s+(?:pretty |really |very |fairly |quite |kind of |a bit )?"
                  r"(excellent|great|perfect|good|decent|fair|okay|ok|average|not great|poor|bad|rebuilding|limited)", t)
    if m:
        w = m.group(1)
        if w in ("excellent", "great", "perfect", "very good"):
            return "Excellent"
        if w in ("good", "decent"):
            return "Good"
        if w in ("fair", "okay", "ok", "average", "not great"):
            return "Fair"
        return "Rebuilding"
    return None


def monthly_payment(principal: float, apr_pct: float, months: int) -> int:
    """Standard loan amortization: P * r / (1 - (1 + r)^-n), with r = APR / 12."""
    r = apr_pct / 100 / 12
    if r == 0:
        return int(round(principal / months))
    return int(round(principal * r / (1 - (1 + r) ** -months)))


def best_rates(band: str, is_new: bool):
    """Lowest APR per term (48/60/72 months) among lenders that serve this credit band."""
    col = f"apr_{band.lower()}"
    out = []
    for term in (48, 60, 72):
        best = None
        for lender in db.q("SELECT * FROM lenders"):
            base = lender.get(col)
            if base is None or (lender["new_only"] and not is_new):
                continue
            apr = round(base + (lender["add_60"] if term == 60 else lender["add_72"] if term == 72 else 0), 2)
            if best is None or apr < best["apr"]:
                best = {"term": term, "apr": apr, "lender": lender["lender"]}
        if best:
            out.append(best)
    return out


def finance_estimate(vehicle: dict, price: int, down: int, band: str) -> dict:
    financed = max(0, price - (down or 0))
    rows = [dict(r, monthly=monthly_payment(financed, r["apr"], r["term"])) for r in
            best_rates(band, vehicle["condition"] == "New")]
    return {"vehicle": vehicle_title(vehicle), "vin": vehicle["vin"], "price": price, "down_payment": down or 0,
            "amount_financed": financed, "credit_band": band, "options": rows,
            "disclaimer": FINANCE_DISCLAIMER}


def document_checklist(facts: dict) -> list:
    docs = ["Driver's license", "Proof of income (2 recent pay stubs)", "Proof of address (a recent utility bill)",
            "Proof of car insurance"]
    if facts.get("trade_in") and facts["trade_in"] != "None":
        docs.append(f"Title or loan payoff info for your {facts['trade_in']}")
    if facts.get("down_payment"):
        docs.append("Payment method for your down payment")
    return docs
