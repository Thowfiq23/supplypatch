"""Recursive secret/PII redaction for logs, JSON payloads, and LLM prompts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

__all__ = [
    "SENSITIVE_KEYS",
    "redact_payload",
    "redact_text",
]

type RedactedValue = (
    str | int | float | bool | list[RedactedValue] | dict[str, RedactedValue] | None
)

_DB_URL_PATTERN: Final = re.compile(
    r"\b(?:postgres(?:ql)?(?:\+[a-zA-Z0-9_]+)?)://[^\s\"'<>]+",
    re.IGNORECASE,
)
_GROQ_KEY_PATTERN: Final = re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")
_GOOGLE_KEY_PATTERN: Final = re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")
_OPENAI_KEY_PATTERN: Final = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")
_GITHUB_TOKEN_PATTERN: Final = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")
_SLACK_TOKEN_PATTERN: Final = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_JWT_PATTERN: Final = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
_BEARER_PATTERN: Final = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)
_EMAIL_PATTERN: Final = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_PATTERN: Final = re.compile(r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{4}[-\s]?\d{5}(?!\d)")

SENSITIVE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "client_secret",
        "cookie",
        "database_url",
        "db_password",
        "db_url",
        "dsn",
        "groq_api_key",
        "groq_fallback_api_key",
        "password",
        "passwd",
        "patch_approval_secret",
        "private_key",
        "pwd",
        "refresh_token",
        "secret",
        "set_cookie",
        "token",
    }
)
_SENSITIVE_SUFFIXES: Final[tuple[str, ...]] = (
    "_api_key",
    "_database_url",
    "_password",
    "_private_key",
    "_secret",
    "_token",
)


def redact_text(value: str) -> str:
    """Mask known secrets and PII inside one string."""
    redacted = _DB_URL_PATTERN.sub("[REDACTED_DB_URL]", value)
    redacted = _GROQ_KEY_PATTERN.sub("[REDACTED_GROQ_KEY]", redacted)
    redacted = _GOOGLE_KEY_PATTERN.sub("[REDACTED_GOOGLE_API_KEY]", redacted)
    redacted = _OPENAI_KEY_PATTERN.sub("[REDACTED_API_KEY]", redacted)
    redacted = _GITHUB_TOKEN_PATTERN.sub("[REDACTED_GITHUB_TOKEN]", redacted)
    redacted = _SLACK_TOKEN_PATTERN.sub("[REDACTED_SLACK_TOKEN]", redacted)
    redacted = _JWT_PATTERN.sub("[REDACTED_JWT]", redacted)
    redacted = _BEARER_PATTERN.sub("Bearer [REDACTED_TOKEN]", redacted)
    redacted = _EMAIL_PATTERN.sub("[REDACTED_EMAIL]", redacted)
    return _PHONE_PATTERN.sub("[REDACTED_PHONE]", redacted)


def redact_payload(payload: object) -> RedactedValue:
    """Recursively redact strings in dicts, lists, tuples, and nested JSON."""
    return _redact_value(payload, key=None)


def _redact_value(value: object, *, key: str | None) -> RedactedValue:
    """Redact one value, masking the whole value when its key is sensitive."""
    if key is not None and _is_sensitive_key(key):
        return "[REDACTED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        result: dict[str, RedactedValue] = {}
        for raw_key, raw_value in value.items():
            key_text = str(raw_key)
            result[key_text] = _redact_value(raw_value, key=key_text)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, key=None) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_redact_value(item, key=None) for item in value]
    return redact_text(str(value))


def _is_sensitive_key(key: str) -> bool:
    """Return True for secret-bearing field names, including common suffixes."""
    normalized = re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")
    return normalized in SENSITIVE_KEYS or normalized.endswith(_SENSITIVE_SUFFIXES)
