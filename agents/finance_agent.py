"""Finance Agent: monthly payment estimates, lender options and the document checklist.

Rules it never breaks:
  - estimates only: never promises approval, never pulls credit, never asks for an SSN
  - every APR and payment comes from tools (lenders table + amortization formula)
  - APR and loan term are always shown together, with the disclaimer
  - applying for real -> hand off to the human Finance Manager
"""
import re

from core import db, tools
from core.agent_base import Agent, AgentResult, TurnContext

APPLY_RE = re.compile(r"\bapply\b|application|get (me )?approved|guarantee\w*|pre-?approv\w*|run my credit|"
                      r"credit check|sign (the )?papers", re.I)
DOCS_RE = re.compile(r"document|paperwork|what (do|should) i (need to )?bring|what do i need", re.I)
LEASE_RE = re.compile(r"\blease\w*\b", re.I)


class FinanceAgent(Agent):
    order = 4
    name = "finance"
    label = "Finance Agent"
    description = ("Handles money questions after a car is chosen: monthly payment estimates, APR and loan term "
                   "options by credit range, down payments, the documents to bring, and requests to apply for or "
                   "be approved for financing (which go to the human finance manager).")
    keywords = {
        r"\bmonthly\b|\bper month\b|\ba month\b|/mo\b|\bpayments?\b": 3,
        r"\bapr\b|\binterest\b|\brates?\b|\bloan\b|\bdown payment\b|\b\d+k? down\b|\$[\d,]+ down": 3,
        r"\bcredit\b|\bapprov\w*|\bapply\b|\bapplication\b|\bfico\b": 3,
        r"\bdocuments?\b|\bpaperwork\b|\bwhat (do|should) i (need to )?bring\b": 3,
        r"\bfinanc\w*|\blease\b": 1,
    }
    system_prompt = (
        "You are the Finance Agent for Riverbend Motors. Explain the payment estimates in TOOL RESULTS in plain "
        "words: always say the APR and the loan term together, and that these are estimates, not an approval or "
        "an offer of credit. Never promise approval, never ask for an SSN, and never quote a number that isn't in "
        "TOOL RESULTS. A payment table is shown under your message, so just highlight one or two options.")

    async def act(self, ctx: TurnContext) -> AgentResult:
        f = ctx.memory["facts"]
        msg = ctx.message
        parts, tasks = [], []

        if "[SSN removed]" in msg or "[card number removed]" in msg:
            parts.append("For your security, I removed the personal number you shared. Please never send your SSN "
                         "or card details in chat; our finance manager uses a secure application.")
            tasks.append("They shared an SSN, which was removed: tell them not to share it in chat.")

        # ---- wants to apply / be approved: explain, then hand off to the human Finance Manager
        if APPLY_RE.search(msg):
            mgr = db.q1("SELECT name FROM staff WHERE title='Sales Manager'")
            parts.append("I can't promise or guarantee approval: a lender decides that after a credit application, "
                         "which our finance manager handles securely. I've asked them to reach out to you.")
            if f.get("finance_estimate"):
                parts.append(f"In the meantime, your estimate was {f['finance_estimate']}.")
            ctx.log("tool", "handoff_to_finance_manager", {"reason": "customer wants to apply / be approved"})
            return AgentResult(
                tool_results={"handoff": "Finance Manager", "latest_estimate": f.get("finance_estimate")},
                instructions=" ".join(tasks) + " Say you can't promise or guarantee approval; the finance manager "
                             "will reach out with a secure application.",
                mock_reply=" ".join(parts), handoff="Finance Manager",
                summary_note="Customer asked to apply / be approved; handed to the finance manager (no promises made).")

        vehicle = self._vehicle(f)
        docs = tools.document_checklist(f)
        ctx.log("tool", "document_checklist", {"documents": docs})

        # ---- just asking about documents
        if DOCS_RE.search(msg) and not re.search(r"payment|monthly|apr|rate", msg, re.I):
            mock = "Here's what to bring for financing: " + "; ".join(docs) + "."
            return AgentResult(tool_results={"documents": docs}, mock_reply=" ".join(parts + [mock]),
                               instructions=" ".join(tasks) + " List the documents to bring.",
                               summary_note="Shared the financing document checklist.",
                               payment={"kind": "documents", "documents": docs})

        if LEASE_RE.search(msg):
            parts.append("Lease quotes depend on mileage and residual values, so our finance manager prepares "
                         "those. Here's what a loan would look like for comparison.")

        if not vehicle:
            mock = ("Happy to estimate payments! Which vehicle are you interested in? I can show you some options "
                    "first if you'd like.")
            return AgentResult(tool_results={"documents": docs}, mock_reply=" ".join(parts + [mock]),
                               instructions=" ".join(tasks) + " Ask which vehicle they want a payment estimate for.",
                               summary_note="Customer asked about financing before picking a car.")

        # price: the offer we already made on this car, otherwise the list price
        offer = next((o for o in f.get("offers", []) if o["vin"] == vehicle["vin"]), None)
        price = offer["offer_price"] if offer else vehicle["list_price"]
        band = f.get("credit_band")
        assumed = band is None
        band = band or "Good"
        down = f.get("down_payment") or 0
        est = tools.finance_estimate(vehicle, price, down, band)
        ctx.log("tool", "finance_estimate", est)

        if not est["options"]:
            mock = ("Our partner lenders would need to review your application for that credit range, so I'll have "
                    "our finance manager reach out with options.")
            return AgentResult(tool_results={"estimate": est}, mock_reply=" ".join(parts + [mock]),
                               instructions="No lender options for this credit range; offer the finance manager.",
                               summary_note="No estimate available for this credit range; offered finance manager.")

        mid = next(o for o in est["options"] if o["term"] == 60) if any(o["term"] == 60 for o in est["options"]) \
            else est["options"][0]
        f["finance_estimate"] = (f"{tools.money(mid['monthly'])}/month for {mid['term']} months at "
                                 f"{mid['apr']:.2f}% APR on the {est['vehicle']}")
        parts.append(
            f"For the {est['vehicle']} at {tools.money(price)}"
            + (f" with {tools.money(down)} down" if down else " with no money down")
            + f", you'd finance {tools.money(est['amount_financed'])}. With {band.lower()} credit"
            + (" (I assumed good credit, so tell me if yours is different)" if assumed else "")
            + f", a {mid['term']}-month loan at {mid['apr']:.2f}% APR comes to about {tools.money(mid['monthly'])} "
              f"a month.")
        parts.append("The other terms are in the table below. These are estimates only, not an approval; taxes and "
                     "fees aren't included.")
        if assumed:
            tasks.append("Credit range is unknown: say you assumed good credit and ask how they'd describe theirs.")
        if not f.get("down_payment"):
            tasks.append("Mention a down payment would lower the monthly amount.")

        card = {"kind": "payment", **est, "documents": docs, "assumed_credit": assumed}
        return AgentResult(
            tool_results={"estimate": est, "documents": docs, "credit_band_assumed": assumed},
            instructions=" ".join(tasks) + " Explain the 60-month option (APR + term + monthly amount together), "
                         "mention the table shows other terms, and say it's an estimate, not an approval.",
            mock_reply=" ".join(parts), payment=card,
            summary_note=f"Estimated payments for the {est['vehicle']}: {f['finance_estimate']} ({band} credit"
                         + (", assumed" if assumed else "") + ").")

    @staticmethod
    def _vehicle(f):
        vin = f.get("focus_vin") or (f["cars_liked"][-1]["vin"] if f.get("cars_liked") else None) \
            or ((f.get("appointment") or {}).get("vin")) \
            or (f["last_shown"][0]["vin"] if f.get("last_shown") else None)
        return tools.get_vehicle(vin) if vin else None


AGENT = FinanceAgent()
