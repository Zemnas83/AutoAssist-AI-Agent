"""Lead Qualification Agent: learns what the customer needs and scores the lead."""
import re

from core import tools
from core.agent_base import Agent, AgentResult, TurnContext

QUESTIONS = {
    "What type of vehicle?": "What kind of vehicle are you thinking about: an SUV, sedan, truck or minivan?",
    "Budget?": "Do you have a budget in mind?",
    "When do they want to buy?": "When are you hoping to buy: this week, this month, or still browsing?",
    "Cash, finance or lease?": "Are you planning to pay cash, finance, or lease?",
    "Any trade-in?": "Will you be trading in a vehicle?",
}
FINANCE_Q = re.compile(r"financ\w*|credit|approv\w*|apr|interest rate|loan|monthly payment|down payment", re.I)


class LeadAgent(Agent):
    order = 1
    name = "lead"
    label = "Lead Agent"
    description = ("Greets customers and learns about them: budget, vehicle type, timeline, trade-in, "
                   "payment method (cash/finance/lease), and personal details like family, pets or commute. "
                   "Not for payment estimates, credit or approval questions (that's the finance agent).")
    keywords = {
        r"\b(hi|hello|hey|good (morning|afternoon|evening))\b": 1,
        r"\bmy name\b|\bi'?m [a-z]+\b": 1,
        r"\bbudget\b|\bafford\b": 2,
        r"\btrade[- ]?in\b|\btrading\b": 3,
        r"\bfinanc\w*|\blease\b|\bcash\b": 1,
        r"\b(this|next) (week|month)\b|\bjust browsing\b|\bno rush\b": 1,
    }
    system_prompt = (
        "You are the Lead Qualification Agent for Riverbend Motors. Have a warm, natural conversation "
        "(not a form) to learn the customer's vehicle type, budget, timeline, trade-in and payment method. "
        "Acknowledge what they just told you, especially personal details, then ask ONE question for the "
        "most important missing item. If they ask about financing or credit, explain that our finance "
        "manager reviews every application and you cannot promise approval or quote rates.")

    async def act(self, ctx: TurnContext) -> AgentResult:
        f = ctx.memory["facts"]
        score = tools.score_lead(f)
        ctx.log("tool", "score_lead", {"score": score["score"], "tier": score["tier"],
                                       "factors": score["factors"]})

        finance_question = bool(FINANCE_Q.search(ctx.message)) and re.search(r"\?|guarantee|approv|rate|credit", ctx.message, re.I)
        next_q = next((QUESTIONS[q] for q in f["open_questions"] if q in QUESTIONS), None)

        # ---- deterministic reply for mock mode
        parts = []
        if "[SSN removed]" in ctx.message or "[card number removed]" in ctx.message:
            parts.append("For your security, I removed the personal number you shared. Please never send "
                         "your SSN or card details in chat.")
        if finance_question:
            parts.append("I can't promise financing approval, since a lender decides that, but I can estimate "
                         "monthly payments once you've picked a car, and our finance manager can reach out.")
        ack = self._acknowledge(ctx.changes, f)
        if ack and not finance_question:
            parts.append(ack)
        if next_q:
            parts.append(next_q)
        elif not finance_question:
            parts.append("I have everything I need. Want me to pull up some vehicles that fit?")
        mock = " ".join(parts) or "Thanks! How can I help with your next vehicle?"

        task = "Ask about: " + next_q if next_q else "Offer to show matching vehicles."
        if finance_question:
            task = ("They asked about financing/credit: say you can't promise approval or quote rates, and offer "
                    "to have the finance manager reach out. " + task)
        if "[SSN removed]" in ctx.message:
            task = "They shared an SSN, which was removed: tell them not to share it in chat. " + task

        return AgentResult(
            tool_results={"lead_score": score, "missing_info": f["open_questions"]},
            instructions=task,
            mock_reply=mock,
            summary_note=self._summary(ctx.changes, f, finance_question),
        )

    @staticmethod
    def _acknowledge(changes, f):
        notes = [c[len("Noted: "):] for c in changes if c.startswith("Noted: ")]
        bits = []
        if f.get("name") and any(c.startswith("Name:") for c in changes):
            bits.append(f"Nice to meet you, {f['name'].split()[0]}!")
        if any(c.startswith("Looking for:") or c.startswith("Switched") for c in changes) or \
                any(c.startswith("Budget:") for c in changes):
            what = f.get("body_type") or "vehicle"
            noun = "an SUV" if what == "SUV" else f"a {what.lower()}"
            if f.get("budget"):
                bits.append(f"Got it: {noun} around {tools.money(f['budget'])}.")
            else:
                bits.append(f"Got it: you're looking for {noun}.")
        if notes:
            nice = [n[0].lower() + n[1:] for n in notes[:3]]
            bits.append("Thanks for sharing that (" + "; ".join(nice) + "). I'll keep it in mind when we look at cars.")
        other = []
        for c in changes:
            key, _, val = c.partition(": ")
            if key == "Trade-in":
                other.append(f"trading in your {val}")
            elif c == "No trade-in":
                other.append("no trade-in")
            elif key == "Payment":
                other.append({"Finance": "financing", "Cash": "paying cash", "Lease": "leasing"}.get(val, val))
            elif key == "Timeline":
                other.append(f"buying {val}" if not val.startswith("just") else val)
        if other:
            bits.append("Great: " + ", ".join(other) + ".")
        return " ".join(bits)

    @staticmethod
    def _summary(changes, f, finance_question):
        if finance_question:
            return "Customer asked about financing approval; told them approval can't be promised and offered the finance manager."
        learned = [c for c in changes if not c.startswith("Must-have")]
        if not learned:
            return ""
        clean = [c.replace("Noted: ", "").replace(": ", " ") for c in learned[:5]]
        return "Learned: " + "; ".join(clean) + "."


AGENT = LeadAgent()
