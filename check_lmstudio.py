"""
Check that AutoAssist can talk to LM Studio.

Run:  python3 check_lmstudio.py

It checks, in order:
  1. the LM Studio server is reachable (GET /v1/models)
  2. the model in .env (LMSTUDIO_MODEL) exists
  3. a structured JSON answer works (used for routing and memory)
  4. a streamed reply works and isn't eaten by hidden "thinking"
"""
import asyncio
import json
import time

import config
from core import llm

OK, BAD, WARN = "\033[92m✓\033[0m", "\033[91m✗\033[0m", "\033[93m!\033[0m"


async def main():
    print(f"\nLM Studio address: {config.LMSTUDIO_BASE_URL}")
    print(f"Model in .env:     {config.LMSTUDIO_MODEL or '(first listed model)'}\n")

    # 1 + 2
    status = await llm.refresh_status(force=True)
    if not status["connected"]:
        print(f"{BAD} Can't reach LM Studio.")
        print("  - In LM Studio, open Developer -> Local Server and switch Status to Running.")
        print("  - Check that 'Reachable at' matches LMSTUDIO_BASE_URL in .env (plus /v1).")
        return
    print(f"{OK} LM Studio is running. Models it lists: {', '.join(status['models'])}")
    if not status["model_listed"]:
        print(f"{BAD} No model called '{status['model']}'. Copy the 'API Model Identifier' from LM Studio "
              f"into LMSTUDIO_MODEL in .env.")
        return
    print(f"{OK} Found model '{status['model']}'")

    # 3
    schema = {"type": "object", "additionalProperties": False,
              "properties": {"agent": {"type": "string", "enum": ["lead", "inventory", "scheduling"]},
                             "confidence": {"type": "number"}},
              "required": ["agent", "confidence"]}
    t0 = time.time()
    out = await llm.json_call(
        [{"role": "system", "content": "Route the customer's message to an agent. Return JSON." +
          (" /no_think" if config.DISABLE_THINKING else "")},
         {"role": "user", "content": "Can I book a test drive on Saturday?"}],
        schema, "route", config.MAX_TOKENS_ROUTING)
    secs = time.time() - t0
    if out and out.get("agent"):
        good = out["agent"] == "scheduling"
        print(f"{OK if good else WARN} Structured JSON works ({secs:.1f}s): {json.dumps(out)}"
              + ("" if good else "  (expected 'scheduling', but the format is fine)"))
    else:
        print(f"{BAD} Structured JSON failed ({secs:.1f}s). Try another model, or check LM Studio's Server Logs.")

    # 4
    t0 = time.time()
    first, text = None, ""
    try:
        async for piece in llm.stream_text(
                [{"role": "system", "content": "You are a friendly car dealership assistant. Answer in one sentence." +
                  (" /no_think" if config.DISABLE_THINKING else "")},
                 {"role": "user", "content": "Hi! I'm looking for a family SUV."}], config.MAX_TOKENS_REPLY):
            first = first or time.time()
            text += piece
    except Exception as e:
        print(f"{BAD} Streaming request failed: {e!r}. Check LM Studio's Server Logs.")
        return
    total = time.time() - t0
    stats = llm.last_stream
    if text.strip():
        print(f"{OK} Streaming works: first words after {(first - t0):.1f}s, done in {total:.1f}s")
        print(f"    Reply: {text.strip()[:160]}")
        if stats.get("reasoning_chars"):
            print(f"{WARN} The model also 'thought' for {stats['reasoning_chars']} hidden characters, which slows replies."
                  f" Turn off thinking/reasoning for this model in LM Studio if you can.")
    else:
        print(f"{BAD} The stream returned no visible text ({total:.1f}s).")
        if stats.get("reasoning_chars"):
            print("    The model used its whole budget thinking. Turn off thinking/reasoning in LM Studio's model "
                  "settings, or raise MAX_TOKENS_REPLY in .env (e.g. 1200).")

    print("\nAll set! Run:  python3 app.py   then open http://localhost:8000\n")


if __name__ == "__main__":
    asyncio.run(main())
