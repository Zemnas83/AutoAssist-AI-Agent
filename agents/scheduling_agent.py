"""Scheduling Agent: books test drives and appointments from plain-language requests."""
import re
from datetime import date

from core import tools
from core.agent_base import Agent, AgentResult, TurnContext


class SchedulingAgent(Agent):
    order = 3
    name = "scheduling"
    label = "Scheduling Agent"
    description = ("Books, changes and confirms test drives and showroom appointments, using the staff "
                   "calendar. Understands plain language like 'Saturday morning' or 'tomorrow at 2'.")
    keywords = {
        r"\btest[- ]?drive\b|\bbook\b|\bschedul\w*|\bappointment\b|\breschedul\w*": 4,
        r"\bcome (in|by|see)\b|\bstop by\b|\bvisit\b|\bsee it\b|\bcheck it out\b": 3,
        r"\b(mon|tues|wednes|thurs|fri|satur|sun)day\b|\btomorrow\b|\btoday\b|\bweekend\b": 2,
        r"\bmorning\b|\bafternoon\b|\bevening\b|\b\d{1,2}\s?(am|pm)\b|\bworks for me\b": 2,
    }
    system_prompt = (
        "You are the Scheduling Agent for Riverbend Motors. Confirm bookings or offer the open time slots "
        "listed in TOOL RESULTS only; never invent a time. Mention the salesperson's name and the vehicle. "
        "Keep it short and friendly, and say what to bring (driver's license; trade-in title if trading in).")

    async def act(self, ctx: TurnContext) -> AgentResult:
        f = ctx.memory["facts"]
        vehicle = None
        vin = f.get("focus_vin") or (f["cars_liked"][-1]["vin"] if f.get("cars_liked") else None) \
            or (f["last_shown"][0]["vin"] if f.get("last_shown") else None)
        if vin:
            vehicle = tools.get_vehicle(vin)

        # Customer picking one of the slots we offered last time ("the first one", "10am works")
        options = f.get("slot_options") or []
        chosen = self._pick_offered(ctx.message, options)

        day, hours = tools.parse_when(ctx.message)
        ctx.log("tool", "parse_when", {"day": day.isoformat() if day else None, "hours": hours})

        slot = None
        if chosen:
            slot = chosen
        elif day or hours:
            found = tools.find_slots(day, hours, limit=1)
            ctx.log("tool", "check_availability", {"day": str(day), "hours": hours, "open": len(found)})
            slot = found[0] if found else None

        if slot:
            appt = tools.book_slot(ctx.conversation_id, f.get("name"), slot, vehicle)
            ctx.log("tool", "book_slot", appt)
            f["appointment"] = {k: appt[k] for k in ("when", "rep", "vehicle", "vin", "confirmation")}
            f["slot_options"] = []
            bring = "your driver's license"
            if f.get("trade_in") and f["trade_in"] != "None":
                bring += f" and the title for your {f['trade_in']}"
            mock = (f"You're all set! I booked a {appt['kind'].lower()} "
                    + (f"of the {appt['vehicle']} " if appt["vehicle"] else "")
                    + f"for {appt['when']} with {appt['rep']}. Your confirmation number is {appt['confirmation']}. "
                    f"Please bring {bring}. See you then!")
            return AgentResult(
                tool_results={"booking": appt},
                instructions="Confirm the booking with the time, salesperson, vehicle and confirmation number, and what to bring.",
                mock_reply=mock, appointment=appt,
                summary_note=f"Booked {appt['kind'].lower()} for {appt['when']} with {appt['rep']}"
                             + (f" ({appt['vehicle']})." if appt["vehicle"] else "."))

        # No exact slot: offer alternatives
        alts = tools.find_slots(day, None, limit=3) if day else []
        if not alts:
            alts = tools.find_slots(None, hours, limit=3) if hours else tools.find_slots(None, None, limit=3)
        ctx.log("tool", "check_availability", {"alternatives": len(alts)})
        f["slot_options"] = alts
        opts = [f"{tools.day_label(a['slot_date'])} at {tools.hour_label(a['hour'])} with {a['name']}" for a in alts]
        if day or hours:
            lead = "That time is already booked, but here are the closest openings:"
        else:
            lead = "Happy to set that up! Here are the next open times:"
        mock = lead + " " + "; ".join(f"({i}) {o}" for i, o in enumerate(opts, 1)) + ". Which works best for you?"
        return AgentResult(
            tool_results={"open_slots": opts, "vehicle": tools.vehicle_title(vehicle) if vehicle else None},
            instructions="Offer these open slots (only these) and ask which works best.",
            mock_reply=mock, summary_note="Offered test-drive times: " + "; ".join(opts) + ".")

    @staticmethod
    def _pick_offered(msg, options):
        if not options:
            return None
        t = msg.lower()
        for word, idx in {"first": 0, "1": 0, "second": 1, "2": 1, "third": 2, "3": 2}.items():
            if re.search(rf"\b{word}\b(?! ?(am|pm|:))", t) and idx < len(options):
                return options[idx]
        _, hours = tools.parse_when(msg)
        if hours:
            for o in options:
                if o["hour"] in hours:
                    return o
        return None


AGENT = SchedulingAgent()
