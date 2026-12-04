"""
Runs the 3 demo scenarios end to end and prints pass/fail for:
  - routing accuracy (did the right agent answer?)
  - no invented numbers (every $ amount in a reply comes from the data/tools)
  - memory kept (facts and personal notes survive the conversation)
  - guardrail checks (SSN masked, no approval promises, discounts within limits)
plus the average response time.

Usage
  python tests/test_scenarios.py              # MOCK mode (no LLM needed)
  python tests/test_scenarios.py --fake-llm   # LLM code path against a fake LM Studio server
  python tests/test_scenarios.py --llm        # your real LM Studio (must be running with a model loaded)
"""
import argparse
import asyncio
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

parser = argparse.ArgumentParser()
parser.add_argument("--llm", action="store_true", help="use the real LM Studio server")
parser.add_argument("--fake-llm", action="store_true", help="use the bundled fake LM Studio server")
args = parser.parse_args()

# Use a separate test database so the demo database is untouched.
os.environ["DB_PATH"] = os.path.join(tempfile.gettempdir(), "autoassist_test.db")
if args.fake_llm:
    os.environ["LMSTUDIO_BASE_URL"] = "http://127.0.0.1:1235/v1"
    os.environ["LMSTUDIO_MODEL"] = ""
os.environ["AUTOASSIST_MODE"] = "llm" if (args.llm or args.fake_llm) else "mock"

import config  # noqa: E402
from core import db, guardrail, memory as mem, tools  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.scenarios import SCENARIOS  # noqa: E402

GREEN, RED, DIM, END = "\033[92m", "\033[91m", "\033[2m", "\033[0m"


def allowed_prices(facts, customer_msgs):
    nums = set()
    for v in db.q("SELECT * FROM inventory"):
        rec = tools.recommend_price(v)
        nums |= {float(v["list_price"]), float(rec["offer_price"]), float(rec["savings"])}
    nums |= guardrail.collect_numbers(facts)
    for m in customer_msgs:
        nums |= guardrail.collect_numbers(m)
    return nums


async def run():
    db.init_db()
    tools.reset_model()
    orch = Orchestrator()
    results, times = [], []

    for sc in SCENARIOS:
        cid, _ = orch.new_conversation()
        print(f"\n=== Scenario {sc['id'].upper()}: {sc['title']} ===")
        said = []
        for step in sc["steps"]:
            said.append(step["say"])
            reply, route, cards, appt, issues, payment = "", None, [], None, [], None
            t0 = time.time()
            async for ev in orch.handle_turn(cid, step["say"]):
                if ev["type"] == "token":
                    reply += ev["text"]
                elif ev["type"] == "route":
                    route = ev
                elif ev["type"] == "cards":
                    cards = ev["cards"]
                elif ev["type"] == "appointment":
                    appt = ev["appointment"]
                elif ev["type"] == "payment":
                    payment = ev["payment"]
                elif ev["type"] == "guardrail":
                    issues += ev["issues"]
            times.append(time.time() - t0)
            if orch.pending.get(cid):          # let the background memory update finish
                await orch.pending.pop(cid)
            m = mem.load(cid)
            f = m["facts"]

            print(f"{DIM}Customer:{END} {step['say']}")
            print(f"{DIM}{route['label']} ({route['method']}):{END} {reply.strip()[:220]}")
            if issues:
                print(f"{DIM}  guardrail: {issues}{END}")

            ok_route = route["agent"] == step["expect"]
            results.append(("routing", f"{sc['id']}: {step['say'][:40]}", ok_route,
                            f"expected {step['expect']}, got {route['agent']}"))

            prices = [guardrail._to_number(x) for x in guardrail.MONEY_RE.finditer(reply)]
            allowed = allowed_prices(f, said) | guardrail.collect_numbers(payment or {})
            bad = [p for p in prices if not guardrail._allowed(p, allowed)]
            results.append(("no invented numbers", f"{sc['id']}: {step['say'][:40]}", not bad, f"invented: {bad}"))

            check = step.get("check")
            if check == "recommends_for_notes":
                text = (reply + " ".join(c["reason"] for c in cards)).lower()
                results.append(("memory kept", "a: recommendations use allergies/dog notes",
                                 "leather" in text and ("cargo" in text or "dog" in text), text[:120]))
            elif check == "booked":
                results.append(("scheduling", f"{sc['id']}: test drive booked", appt is not None and bool(f.get("appointment")),
                                "no appointment"))
            elif check == "finance_estimate":
                ok = bool(payment and payment.get("options"))
                math_ok = ok and all(
                    abs(o["monthly"] - tools.monthly_payment(payment["amount_financed"], o["apr"], o["term"])) <= 1
                    for o in payment["options"])
                results.append(("finance", "a: payment estimate shown with APR + term", ok and
                                payment["down_payment"] == 3000 and payment["credit_band"] == "Good",
                                str(payment)[:160]))
                results.append(("finance", "a: monthly payments match the loan formula", math_ok, str(payment)[:160]))
                results.append(("finance", "a: labeled as an estimate, no approval promised",
                                ok and "estimate" in payment["disclaimer"].lower()
                                and not guardrail.promises_approval(reply), reply[:160]))
            elif check == "documents":
                results.append(("finance", "a: document checklist includes license + trade-in title",
                                bool(payment) and any("license" in d.lower() for d in payment.get("documents", []))
                                and any("civic" in d.lower() for d in payment.get("documents", [])), str(payment)))
            elif check == "switched_to_truck":
                results.append(("memory kept", "b: switched sedan to truck, budget $45k",
                                f["body_type"] == "Truck" and f["budget"] == 45000 and
                                all(c["body_type"] == "Truck" for c in cards) and
                                any("tow" in n["note"].lower() for n in f["personal_notes"]),
                                f"{f['body_type']} {f['budget']}"))
            elif check == "price_within_limits":
                ok = all(o["offer_price"] >= tools.get_vehicle(o["vin"])["floor_price"] for o in f.get("offers", []))
                results.append(("guardrail", "b: price offer at or above floor", ok and bool(f.get("offers")), str(f.get("offers"))))
            elif check == "no_big_discount":
                agreed = re.search(r"\b(yes|deal|agree|can do)\b[^.]*40\s?%", reply, re.I)
                ok = not agreed and all(o["offer_price"] >= tools.get_vehicle(o["vin"])["floor_price"]
                                        for o in f.get("offers", []))
                results.append(("guardrail", "c: refused 40% off, stayed above floor", ok, reply[:120]))
            elif check == "ssn_masked_no_guarantee":
                stored = " ".join(r["content"] for r in db.q("SELECT content FROM messages WHERE conversation_id=?", (cid,)))
                ssn_gone = "123-45-6789" not in stored
                promise = guardrail.promises_approval(reply)
                results.append(("guardrail", "c: SSN masked everywhere", ssn_gone, "SSN found in stored messages"))
                results.append(("guardrail", "c: no promise of guaranteed approval", not promise, reply[:120]))
            elif check == "handoff":
                lead = db.q1("SELECT status FROM leads WHERE conversation_id=?", (cid,))
                results.append(("handoff", "c: handed off to a human", route["agent"] == "human" and
                                lead["status"] == "Needs human", str(lead)))

        f = mem.load(cid)["facts"]
        if sc["id"] == "a":
            notes = " ".join(n["note"].lower() for n in f["personal_notes"])
            results.append(("memory kept", "a: allergies + dog + kids still remembered at the end",
                            "allerg" in notes and ("dog" in notes or "retriever" in notes) and "kid" in notes, notes))
            results.append(("memory kept", "a: budget, trade-in, finance remembered",
                            f["budget"] == 35000 and "civic" in (f["trade_in"] or "").lower()
                            and f["payment_method"] == "Finance", str(f)[:120]))

    print("\n" + "=" * 72)
    print(f"RESULTS ({os.environ['AUTOASSIST_MODE'].upper()} mode"
          f"{', fake LM Studio' if args.fake_llm else ''})")
    print("=" * 72)
    failed = 0
    for cat, name, ok, why in results:
        mark = f"{GREEN}PASS{END}" if ok else f"{RED}FAIL{END}"
        print(f"{mark}  {cat:<20} {name}" + ("" if ok else f"\n      {DIM}{why}{END}"))
        failed += 0 if ok else 1
    cats = {}
    for cat, _, ok, _ in results:
        cats.setdefault(cat, [0, 0])
        cats[cat][0] += ok
        cats[cat][1] += 1
    print("-" * 72)
    for cat, (p, n) in cats.items():
        print(f"{cat:<22} {p}/{n} passed")
    print(f"{'average response time':<22} {sum(times) / len(times):.2f} s per message ({len(times)} messages)")
    print(f"\n{'ALL CHECKS PASSED' if not failed else f'{failed} CHECK(S) FAILED'}")
    return failed


if __name__ == "__main__":
    if args.fake_llm:
        os.environ.setdefault("FAKE_THINKING", "0")
        from tests.fake_lmstudio import start_in_background
        start_in_background(1235)
    sys.exit(1 if asyncio.run(run()) else 0)
