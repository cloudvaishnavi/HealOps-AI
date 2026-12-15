"""Apply deterministic redaction before any log text leaves the host."""

import re

RULES = (
    re.compile(r"(?i)\b(?:bearer|basic)\s+[^\s,;]+"),
    re.compile(r"(?i)\b(?:authorization|password|passwd|token|secret|api[-_ ]?key|cookie|session[-_ ]?id)"
               r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/]+@[^\s]+"),
    re.compile(r"\b(?:hoa_[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_.-]{12,})\b"),
    re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
    re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"),
)
WITHHELD = "[message withheld]"


def redact(message: str) -> str:
    clean = "".join(character if character.isprintable() else " " for character in message)
    if "PRIVATE KEY" in clean.upper():
        return "[REDACTED]"
    for rule in RULES:
        clean = rule.sub("[REDACTED]", clean)
    return " ".join(clean.split())[:512]
