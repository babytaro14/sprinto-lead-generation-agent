"""Split an email into subject / hook / body / CTA so a correction says WHICH part changed (S3 p34)."""
import difflib
import re

_GREETING = re.compile(r"^(?:hi|hello|hey|dear|good (?:morning|afternoon))\b[^\n]{0,40}[,!]?$", re.I)
_SIGNOFF = re.compile(r"^(?:best|thanks|thank you|cheers|regards|kind regards|warm regards|all the best)\b", re.I)


def split(text):
    """text is 'Subject: ...\\n\\nbody' or just a body. Returns {subject, hook, body, cta}."""
    subject, rest = "", text or ""
    m = re.match(r"\s*Subject:\s*(.*?)\n", rest)
    if m:
        subject, rest = m.group(1).strip(), rest[m.end():]
    paras = [p.strip() for p in re.split(r"\n\s*\n", rest) if p.strip()]
    # greeting on its own line, or as the first line of the first paragraph
    if paras:
        first = paras[0].splitlines()
        if _GREETING.match(first[0].strip()):
            paras[0] = "\n".join(first[1:]).strip()
            if not paras[0]:
                paras.pop(0)
    while paras and (_SIGNOFF.match(paras[-1]) or len(paras[-1].split()) <= 3):
        paras.pop()
    if paras and _SIGNOFF.search(paras[-1].splitlines()[-1]):
        lines = paras[-1].splitlines()
        cut = next(i for i, ln in enumerate(lines) if _SIGNOFF.match(ln.strip()))
        paras[-1] = "\n".join(lines[:cut]).strip()
        if not paras[-1]:
            paras.pop()
    if not paras:
        return {"subject": subject, "hook": "", "body": "", "cta": ""}
    if len(paras) == 1:
        sents = re.split(r"(?<=[.!?])\s+", paras[0])
        hook = sents[0]
        cta = sents[-1] if len(sents) > 1 and "?" in sents[-1] else ""
        body = " ".join(sents[1:len(sents) - (1 if cta else 0)])
        return {"subject": subject, "hook": hook, "body": body, "cta": cta}
    cta = paras[-1] if "?" in paras[-1] or len(paras) > 2 else ""
    body_paras = paras[1:-1] if cta else paras[1:]
    return {"subject": subject, "hook": paras[0], "body": "\n\n".join(body_paras), "cta": cta}


def share_changed(a, b):
    """Share of words changed, 0..1 (the deck's 'share of text changed')."""
    aw, bw = (a or "").split(), (b or "").split()
    if not aw and not bw:
        return 0.0
    return round(1 - difflib.SequenceMatcher(None, aw, bw, autojunk=False).ratio(), 4)


def compare(ai_text, final_text, threshold=0.10):
    a, b = split(ai_text), split(final_text)
    out = {}
    for k in ("subject", "hook", "body", "cta"):
        out[k + "_changed"] = int(share_changed(a[k], b[k]) > threshold)
    out["before"], out["after"] = a, b
    return out
