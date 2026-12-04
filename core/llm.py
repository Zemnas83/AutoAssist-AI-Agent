"""
LLM client for LM Studio's OpenAI-compatible local server.

- json_call():   structured answers using LM Studio's JSON-schema output
                 (works with any model, unlike native tool calling).
                 Invalid JSON -> retry once -> return None (caller uses a safe default).
- stream_text(): streams a reply token by token.
- Mode: "llm" when LM Studio is reachable (or forced), otherwise "mock".
"""
import json
import re
import time

import httpx
from openai import AsyncOpenAI

import config

_client = AsyncOpenAI(base_url=config.LMSTUDIO_BASE_URL, api_key=config.LMSTUDIO_API_KEY,
                      timeout=config.LLM_TIMEOUT_SECONDS, max_retries=0)

_mode_override = None          # set from the UI: "auto" | "llm" | "mock"
_status_cache = {"t": 0.0, "connected": False, "model": None, "models": [], "model_listed": False}
_thinking_flag_ok = True       # does the server accept chat_template_kwargs? (turned off after a 400)
last_stream = {}               # info about the most recent streamed reply, for the activity log


def _extra_body():
    """Ask Qwen-style models to skip hidden reasoning, which would use up the reply's token budget."""
    if config.DISABLE_THINKING and _thinking_flag_ok:
        return {"chat_template_kwargs": {"enable_thinking": False}}
    return None


async def _create(**kwargs):
    """chat.completions.create, retrying once without the thinking flag if the server rejects it."""
    global _thinking_flag_ok
    extra = _extra_body()
    try:
        return await _client.chat.completions.create(**kwargs, **({"extra_body": extra} if extra else {}))
    except Exception as e:
        if extra and getattr(e, "status_code", None) == 400:
            _thinking_flag_ok = False
            return await _client.chat.completions.create(**kwargs)
        raise


def set_mode(mode: str):
    global _mode_override
    _mode_override = mode if mode in ("auto", "llm", "mock") else None
    _status_cache["t"] = 0.0


def configured_mode() -> str:
    return _mode_override or config.MODE


async def refresh_status(force: bool = False) -> dict:
    """Ask LM Studio which models are loaded (GET /v1/models). Cached for 10 s."""
    now = time.time()
    if not force and now - _status_cache["t"] < 10:
        return _status_cache
    try:
        async with httpx.AsyncClient(timeout=2.0) as h:
            r = await h.get(config.LMSTUDIO_BASE_URL.rstrip("/") + "/models",
                            headers={"Authorization": f"Bearer {config.LMSTUDIO_API_KEY}"})
            r.raise_for_status()
            ids = [m["id"] for m in r.json().get("data", [])]
            # Skip embedding models when picking a chat model.
            chat_ids = [i for i in ids if "embed" not in i.lower()] or ids
            model = config.LMSTUDIO_MODEL or (chat_ids[0] if chat_ids else None)
            _status_cache.update(connected=bool(model), model=model, models=ids,
                                 model_listed=model in ids)
    except Exception:
        _status_cache.update(connected=False, model=None, models=[], model_listed=False)
    _status_cache["t"] = now
    return _status_cache


async def effective_mode() -> str:
    mode = configured_mode()
    if mode == "mock":
        return "mock"
    status = await refresh_status()
    if mode == "llm":
        return "llm"  # forced: errors will surface and fall back per call
    return "llm" if status["connected"] else "mock"


def model_name() -> str:
    return config.LMSTUDIO_MODEL or _status_cache.get("model") or "local-model"


# ----------------------------------------------------------------- parsing helpers

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def clean_text(text: str) -> str:
    """Remove hidden reasoning blocks that some models (e.g. Qwen3) print."""
    text = _THINK_RE.sub("", text)
    if "<think>" in text:            # unterminated block
        text = text.split("<think>")[0]
    return text.strip()


def _parse_json(text: str):
    text = clean_text(text)
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


# ----------------------------------------------------------------- calls

async def json_call(messages, schema: dict, name: str, max_tokens: int):
    """Return a dict that follows `schema`, or None if the model fails twice."""
    for attempt in range(2):
        try:
            resp = await _create(
                model=model_name(),
                messages=messages,
                temperature=config.TEMPERATURE,
                max_tokens=max_tokens,
                response_format={"type": "json_schema",
                                 "json_schema": {"name": name, "strict": True, "schema": schema}},
            )
            return _parse_json(resp.choices[0].message.content or "")
        except Exception as e:  # bad JSON, timeout, server error
            last = e
            continue
    print(f"[llm] json_call '{name}' failed twice: {last!r}")
    return None


async def stream_text(messages, max_tokens: int):
    """Yield reply text in small chunks, hiding any <think>...</think> block."""
    stream = await _create(
        model=model_name(),
        messages=messages,
        temperature=config.TEMPERATURE,
        max_tokens=max_tokens,
        stream=True,
    )
    last_stream.clear()
    last_stream.update(content_chars=0, reasoning_chars=0, finish_reason=None)
    buffer, in_think = "", False
    async for chunk in stream:
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        if choice.finish_reason:
            last_stream["finish_reason"] = choice.finish_reason
        # LM Studio may send hidden reasoning separately; we never show it.
        reasoning = getattr(choice.delta, "reasoning_content", None) or getattr(choice.delta, "reasoning", None)
        if reasoning:
            last_stream["reasoning_chars"] += len(reasoning)
        delta = choice.delta.content or ""
        if not delta:
            continue
        last_stream["content_chars"] += len(delta)
        buffer += delta
        while buffer:
            if in_think:
                end = buffer.find("</think>")
                if end == -1:
                    buffer = buffer[-8:]  # keep a tail in case the tag is split
                    break
                buffer = buffer[end + len("</think>"):]
                in_think = False
            else:
                start = buffer.find("<think>")
                if start == -1:
                    # hold back a few chars in case "<think>" is split across chunks
                    safe = len(buffer) - 7 if "<" in buffer[-7:] else len(buffer)
                    if safe > 0:
                        yield buffer[:safe]
                        buffer = buffer[safe:]
                    break
                if start > 0:
                    yield buffer[:start]
                buffer = buffer[start + len("<think>"):]
                in_think = True
    if buffer and not in_think:
        yield buffer
