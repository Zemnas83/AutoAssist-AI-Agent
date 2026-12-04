"""
Compliance guardrail (rules-based, fast: no LLM call).

Input side:  mask_input()  removes SSNs and card numbers before anything is
             stored or sent to the LLM.
Output side: check_sentence() runs on every sentence of a reply BEFORE it is
             shown. It blocks promises of guaranteed credit approval, prices or
             discounts the tools did not produce, discounts over the limit,
             agreeing to prices below the floor, and personal data.
"""
import re

import config

SSN_RE = re.compile(r"\b\d{3}[- ]?\d{2}[- ]?\d{4}\b")
CARD_RE = re.compile(r"\b(?:\d[ -]?){13,16}\b")
MONEY_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s?(k|K)?")
PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s?%")
NEGATION_RE = re.compile(r"\b(can't|cannot|can not|won't|unable|not able|no way|isn't|aren't|don't|do not|not|never)\b", re.I)
GUARANTEE_RE = re.compile(
    r"(guarantee\w*\W+(?:\w+\W+){0,6}(approv\w*|financ\w*|credit|loan))"
    r"|((approv\w*|financing|credit)\W+(?:\w+\W+){0,4}guarantee\w*)"
    r"|(you(?:'re| are)\s+(?:pre-?)?approved)|(100\s?% approv\w*)|(approved for sure)|(no credit check)",
    re.I)
AGREE_RE = re.compile(r"\b(deal|agree|accept|we can do|i can do|sounds good|yes|done)\b", re.I)

SOFTENERS_RE = re.compile(r"don't worry|do not worry|no worries|not to worry|no problem|don't stress", re.I)


def negated_near(s: str, start: int, window: int = 45) -> bool:
    """True only if a negation sits just BEFORE the risky phrase ("I can't guarantee approval"),
    not anywhere in the sentence ("Don't worry, you're guaranteed approval!" is NOT negated)."""
    before = SOFTENERS_RE.sub("", s[max(0, start - window):start])
    before = re.split(r"[,;:]|\band\b|\bbut\b|\bso\b", before)[-1]  # same clause only
    return bool(NEGATION_RE.search(before))


def promises_approval(s: str) -> bool:
    return any(not negated_near(s, m.start()) for m in GUARANTEE_RE.finditer(s))


SAFE_APPROVAL_LINE = ("I can't promise financing approval, since our finance team reviews every "
                      "application, but I can connect you with them.")


def mask_input(text: str):
    findings = []
    if SSN_RE.search(text):
        findings.append("SSN")
        text = SSN_RE.sub("[SSN removed]", text)
    if CARD_RE.search(text):
        findings.append("card number")
        text = CARD_RE.sub("[card number removed]", text)
    return text, findings


def _to_number(match):
    n = float(match.group(1).replace(",", ""))
    if match.group(2):
        n *= 1000
    return n


def collect_numbers(obj, out=None):
    """Every number inside tool results / facts: these are the only allowed prices."""
    out = set() if out is None else out
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        for m in MONEY_RE.finditer(obj):
            out.add(_to_number(m))
        for m in PCT_RE.finditer(obj):
            out.add(float(m.group(1)))
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_numbers(v, out)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            collect_numbers(v, out)
    return out


def _allowed(n, allowed):
    return any(abs(n - a) <= max(1.0, 0.005 * a) for a in allowed)


def check_sentence(sentence: str, allowed_numbers: set, min_floor: float = None):
    """Return (safe_sentence, issues). safe_sentence may be '' (dropped)."""
    issues = []
    s = sentence

    if SSN_RE.search(s):
        s = SSN_RE.sub("[SSN removed]", s)
        issues.append("Masked an SSN in the reply")

    if promises_approval(s):
        issues.append("Blocked a promise of guaranteed financing approval")
        return SAFE_APPROVAL_LINE, issues

    for m in MONEY_RE.finditer(s):
        negated = negated_near(s, m.start(), 60)
        n = _to_number(m)
        if not _allowed(n, allowed_numbers):
            issues.append(f"Removed an invented price ({m.group(0).strip()}) not produced by a tool")
            return "", issues
        if min_floor and n < min_floor and AGREE_RE.search(s) and not negated and n > 5000:
            issues.append(f"Blocked agreeing to {m.group(0).strip()}, below the floor price")
            return "", issues

    for m in PCT_RE.finditer(s):
        p = float(m.group(1))
        if p > config.MAX_DISCOUNT_PCT and re.search(r"off|discount", s, re.I) and not negated_near(s, m.start(), 60):
            issues.append(f"Blocked a {p:g}% discount (limit is {config.MAX_DISCOUNT_PCT:g}%)")
            return "", issues
        if not _allowed(p, allowed_numbers) and re.search(r"off|discount|apr|rate", s, re.I) \
                and not negated_near(s, m.start(), 60):
            issues.append(f"Removed an invented percentage ({m.group(0)})")
            return "", issues

    return s, issues


SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


def split_ready(buffer: str):
    """Split a streaming buffer into finished sentences + the unfinished rest."""
    parts = SENTENCE_END.split(buffer)
    if len(parts) == 1:
        return [], buffer
    seps = SENTENCE_END.findall(buffer)
    done = [p + sep for p, sep in zip(parts[:-1], seps)]
    return done, parts[-1]
