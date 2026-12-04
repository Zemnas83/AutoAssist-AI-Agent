"""Inventory & Pricing Agent: finds matching cars and offers prices within dealer limits."""
import re

import config
from core import tools
from core.agent_base import Agent, AgentResult, TurnContext

PRICE_WORDS = re.compile(r"best price|lowest|discount|deal|% ?off|\boff\b|cheaper|lower|negotiat|offer|how much|price on|out the door", re.I)
ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1}


class InventoryAgent(Agent):
    order = 2
    name = "inventory"
    label = "Inventory Agent"
    description = ("Searches the dealership's inventory, recommends the best-matching vehicles, compares them, "
                   "answers questions about specific cars, and negotiates price within dealer limits.")
    keywords = {
        r"\bshow\b|\boptions\b|\bwhat (do )?you have\b|\bin stock\b|\bavailable\b|\brecommend": 3,
        r"\bsuvs?\b|\bsedans?\b|\btrucks?\b|\bpickups?\b|\bminivans?\b|\bcrossovers?\b": 1,
        r"\bprice\b|\bcost\b|\bdiscount\b|\bdeal\b|% ?off|\boff\b|\bcheaper\b|\bfinal offer\b|\bhow much\b": 3,
        r"\b(like|love|prefer) the\b|\b(first|second|third|last) one\b|\bcompare\b": 3,
        r"\binstead\b|\bactually\b": 1,
        r"\bmpg\b|\bmileage\b|\bfeatures?\b|\bcargo\b|\btow(ing)?\b|\bseats?\b": 1,
    }
    system_prompt = (
        "You are the Inventory & Pricing Agent for Riverbend Motors. Recommend ONLY the vehicles in TOOL "
        "RESULTS (they also appear as cards under your message, so don't list every spec). Say in a few words "
        "why each fits THIS customer, using their facts and personal notes (e.g. leather seats for allergies, "
        "cargo room for a dog). For pricing, quote only the offer_price from TOOL RESULTS; never go lower. "
        "End by suggesting a next step such as a test drive.")

    async def act(self, ctx: TurnContext) -> AgentResult:
        f = ctx.memory["facts"]
        msg = ctx.message
        target = self._target_car(f, msg)

        if PRICE_WORDS.search(msg) and target:
            return self._pricing(ctx, target)
        if target and any(c.startswith("Liked:") for c in ctx.changes):
            return self._describe(ctx, target)
        return self._search(ctx)

    # ------------------------------------------------------------ search
    def _search(self, ctx):
        f = ctx.memory["facts"]
        picks, info = tools.search_inventory(f, limit=3)
        ctx.log("tool", "search_inventory", {**info, "results": [tools.vehicle_title(p) for p in picks]})
        cards = [tools.vehicle_card(p) for p in picks]
        f["last_shown"] = cards
        for c in cards:
            if not any(v["vin"] == c["vin"] for v in f["cars_viewed"]):
                f["cars_viewed"].append({"vin": c["vin"], "title": c["title"], "price": c["price"]})

        if not picks:
            mock = ("I couldn't find an exact match in stock right now. Would you be open to a slightly higher "
                    "budget or a different body style?")
            return AgentResult(tool_results={"search": info, "vehicles": []}, mock_reply=mock,
                               instructions="No vehicles matched. Suggest widening budget or body style.",
                               summary_note="Searched inventory; no exact match.")

        what = f.get("body_type") or "vehicle"
        plural = "SUVs" if what == "SUV" else what.lower() + "s"
        tags = info["tags"]
        intro = f"Here are {len(picks)} {plural} that fit"
        if f.get("budget"):
            intro += f" your {tools.money(f['budget'])} budget"
        intro += ":"
        lines = [intro]
        for i, (p, c) in enumerate(zip(picks, cards), 1):
            lines.append(f"{i}) {c['title']} at {c['price_label']}: {c['reason']}.")
        if "allergies" in tags or "pet" in tags or "kids" in tags or "towing" in tags or "commute" in tags:
            lines.append("I picked these with what you told me in mind.")
        lines.append("Want to know more about one of them, or book a test drive?")
        mock = " ".join(lines)

        return AgentResult(
            tool_results={"search": info, "vehicles": [self._llm_view(p) for p in picks]},
            instructions=("Present these vehicles briefly (cards show the specs). Connect each one to the "
                          "customer's needs and personal notes. Ask which they like or offer a test drive."),
            mock_reply=mock, cards=cards,
            summary_note=f"Showed {len(picks)} {plural}: " + ", ".join(c["title"] for c in cards) + ".",
        )

    # ------------------------------------------------------------ pricing
    def _pricing(self, ctx, car):
        rec = tools.recommend_price(car)
        asked = tools.parse_discount_request(ctx.message, car["list_price"])
        ctx.log("tool", "recommend_price", {**rec, "customer_asked_for": asked})
        f = ctx.memory["facts"]
        f.setdefault("offers", [])
        f["offers"] = [o for o in f["offers"] if o["vin"] != car["vin"]] + [
            {"vin": car["vin"], "title": rec["vehicle"], "offer_price": rec["offer_price"]}]
        f["focus_vin"] = car["vin"]

        too_low = asked is not None and asked < rec["offer_price"]
        card = tools.vehicle_card(dict(car, reasons=[f"Offer: {tools.money(rec['offer_price'])} "
                                                     f"({rec['discount_pct']:g}% off list)"]))
        if too_low:
            asked_pct = round(100 * (car["list_price"] - asked) / car["list_price"])
            mock = (f"I understand you want the best deal. I'm not able to go to {asked_pct}% off on the "
                    f"{rec['vehicle']}, but the best price I can offer is {tools.money(rec['offer_price'])}, "
                    f"which is {tools.money(rec['savings'])} off the {tools.money(rec['list_price'])} list price. "
                    f"If you'd like to discuss it further, I can bring in our sales manager.")
            note = (f"Customer asked for {asked_pct}% off the {rec['vehicle']}; declined, offered best price "
                    f"{tools.money(rec['offer_price'])}.")
            task = (f"The customer asked for about {asked_pct}% off, which is too much. Politely decline, give the "
                    f"offer_price as our best price, and offer to bring in the sales manager.")
        else:
            mock = (f"Good news: the {rec['vehicle']} is listed at {tools.money(rec['list_price'])}, and I can offer "
                    f"it for {tools.money(rec['offer_price'])}, saving you {tools.money(rec['savings'])}. "
                    f"Would you like to come see it? I can book a test drive.")
            note = f"Offered {rec['vehicle']} at {tools.money(rec['offer_price'])} (list {tools.money(rec['list_price'])})."
            task = "Give the offer_price and savings for this vehicle, then suggest a test drive."
        return AgentResult(tool_results={"pricing": rec, "vehicle": self._llm_view(car),
                                         "max_discount_pct": config.MAX_DISCOUNT_PCT},
                           instructions=task, mock_reply=mock, cards=[card], summary_note=note)

    # ------------------------------------------------------------ one car
    def _describe(self, ctx, car):
        tags = tools.note_tags(ctx.memory["facts"])
        feats = car["features"].split("; ")
        highlights = [x for x in feats if any(k in x.lower() for k in
                      ("leather", "cabin air", "third-row", "all-wheel", "tow", "adaptive", "floor mats", "liftgate"))][:3]
        extra = ""
        if "allergies" in tags and "Leather seats" in feats:
            extra = " The leather seats are easier to keep clean with your allergies."
        if "pet" in tags and car["cargo_cuft"] >= 37:
            extra += f" There's {car['cargo_cuft']} cu ft of cargo space for your dog."
        mock = (f"Great choice! The {tools.vehicle_title(car)} is {tools.money(car['list_price'])}, "
                f"{car['mileage']:,} miles, {car['mpg']} MPG, in {car['color'].lower()}"
                + (f", with {', '.join(h.lower() for h in highlights)}" if highlights else "") + "." + extra
                + " Would you like to take it for a test drive?")
        ctx.log("tool", "get_vehicle", {"vin": car["vin"], "title": tools.vehicle_title(car)})
        return AgentResult(tool_results={"vehicle": self._llm_view(car)},
                           instructions="They like this car. Highlight why it fits them, then offer a test drive.",
                           mock_reply=mock, cards=[tools.vehicle_card(dict(car, reasons=highlights))],
                           summary_note=f"Customer liked the {tools.vehicle_title(car)}.")

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _target_car(f, msg):
        shown = f.get("last_shown") or []
        t = msg.lower()
        for word, idx in ORDINALS.items():
            if re.search(rf"\b{word}\b", t) and shown and idx < len(shown):
                return tools.get_vehicle(shown[idx]["vin"])
        for c in shown:
            if c["model"].lower() in t:
                return tools.get_vehicle(c["vin"])
        if re.search(r"\b(it|this one|that one)\b", t) and f.get("focus_vin"):
            return tools.get_vehicle(f["focus_vin"])
        if f.get("focus_vin"):
            return tools.get_vehicle(f["focus_vin"])
        if f.get("cars_liked"):
            return tools.get_vehicle(f["cars_liked"][-1]["vin"])
        return tools.get_vehicle(shown[0]["vin"]) if shown else None

    @staticmethod
    def _llm_view(v):
        return {"title": tools.vehicle_title(v), "condition": v["condition"], "price": v["list_price"],
                "mileage": v["mileage"], "mpg": v["mpg"], "seats": v["seats"], "cargo_cuft": v["cargo_cuft"],
                "tow_lbs": v["tow_lbs"], "color": v["color"], "features": v["features"],
                "why_it_fits": v.get("reasons", [])}


AGENT = InventoryAgent()
