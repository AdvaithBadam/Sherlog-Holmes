"""Redaction of credentials and personal data.

Applied on ingest (so secrets never reach storage) and again on every evidence record
handed to the AI investigation engine."""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_KEYS = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|apikey|authorization|auth[_-]?header|cookie|"
    r"session[_-]?id|private[_-]?key|credential|dsn|connection[_-]?string|access[_-]?key|ssn|card[_-]?number)",
    re.IGNORECASE,
)

_PATTERNS = [
    # scheme://user:password@host  -> keep scheme/host, drop credentials
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^:/\s@]+):([^@\s/]+)@"), r"\1[REDACTED]:[REDACTED]@"),
    # Authorization: Bearer xxx / Basic xxx
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*"), r"\1 [REDACTED]"),
    # key=value / key: value for sensitive keys
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|client[_-]?secret)"
            r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    # JWT-looking strings
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"), REDACTED),
    # Common API key prefixes (Google, AWS, GitHub, Slack, Stripe-like)
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|sk_(live|test)_[A-Za-z0-9]{10,})\b"), REDACTED),
    # Email addresses
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    # Credit-card-like 13-19 digit sequences (with optional separators)
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[REDACTED_NUMBER]"),
]


def redact_text(value: str) -> str:
    if not value:
        return value
    out = value
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return out


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact strings inside dicts/lists. Values under sensitive keys are replaced."""
    if _depth > 8:
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and SENSITIVE_KEYS.search(k) and v is not None and not isinstance(v, (bool, int, float)):
                out[k] = REDACTED
            else:
                out[k] = redact(v, _depth + 1)
        return out
    if isinstance(value, list):
        return [redact(v, _depth + 1) for v in value]
    return value
