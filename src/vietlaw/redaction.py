"""Masking of secrets and personal data before text leaves the system (trace exports, logs, feedback).

Two entry points:

- ``redact_text`` masks, inside one string, things that look like credentials (API keys, bearer tokens, JWTs,
  ``key=value`` assignments, long random strings, the user:password part of a URL) and personal identifiers
  (e-mail addresses, Vietnamese phone numbers, 9- or 12-digit identity card numbers).
- ``redact`` walks a JSON-like value, applies ``redact_text`` to every string, and replaces the whole value of
  any dict key whose name says it holds a credential.

Legal text is full of numbers, so the patterns are deliberately narrow: document numbers (``45/2019/QH14``),
dates, article numbers, amounts of money, provision ids (``ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1``) and
UUIDs are left alone. Every placeholder has the form ``[redacted:<what>]`` and redaction is idempotent: redacting
redacted text changes nothing.

This is pattern matching, not a guarantee. It lowers the chance that a pasted key or a phone number ends up in an
export; it does not find a name, an address, or a secret that looks like an ordinary word.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, cast

REDACTED = "[redacted]"

# Dict keys whose value is replaced wholesale. "token" also matches counts such as input_tokens, hence the
# exception for keys ending in _tokens.
_SENSITIVE_KEY_PARTS = ("api_key", "apikey", "authorization", "password", "secret", "token")
_COUNT_SUFFIX = "_tokens"

# scheme://user:password@host  →  scheme://[redacted:credentials]@host
_URL_USERINFO = re.compile(r"\b([a-z][a-z0-9+.\-]*://)[^\s/@:]+(?::[^\s/@]*)?@", re.IGNORECASE)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*")
_AUTH_SCHEME = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE)
# Keys recognisable by their prefix: OpenAI/Anthropic (sk-, sk-ant-), Google (AIza), GitHub, Slack, AWS.
_PREFIXED_KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-[A-Za-z0-9_\-]{16,}"
    r"|AIza[0-9A-Za-z_\-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r")"
)
# api_key=..., access_token: ..., "password": "..."  (the name may carry a prefix such as client_ or x-).
_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9])((?:[A-Za-z0-9]+[_\-])*(?:api[_\-]?key|key|token|password|passwd|pwd|secret)"
    r"[\"']?\s*[=:]\s*[\"']?)(?!\[redacted)[^\s\"'&,;)\]}]+",
    re.IGNORECASE,
)
_LONG_HEX = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])")
# A long unbroken run of base64 characters. Only masked when it mixes upper case, lower case and digits, which
# random secrets do and URL paths, slugs and provision ids (all lower case) do not.
_LONG_RANDOM = re.compile(r"(?<![A-Za-z0-9+/_\-])[A-Za-z0-9+/_\-]{32,}={0,2}(?![A-Za-z0-9+/_\-])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")

# Numbers are only personal data when they stand alone: not inside a document number (45/2019/QH14), an id
# (ver:...#dieu-1), a date, a UUID or a formatted amount (1.800.000).
_NOT_INSIDE = r"(?<![\w/.,:#+\-])"
_NOT_BEFORE = r"(?![\w/\-]|[.,]\d)"
# 0xxxxxxxxx, +84xxxxxxxxx, 84xxxxxxxxx, optionally grouped 3-3-3 after the first digits (0912 345 678).
_PHONE = re.compile(_NOT_INSIDE + r"(?:\+84|84|0)[ .\-]?\d{3}[ .\-]?\d{3}[ .\-]?\d{3}" + _NOT_BEFORE)
# CMND (9 digits) and CCCD (12 digits), unless the number is an amount of money or a percentage.
_ID_NUMBER = re.compile(
    _NOT_INSIDE + r"(?:\d{12}|\d{9})" + _NOT_BEFORE + r"(?!\s*(?:đồng|đ\b|vnd|vnđ|usd|triệu|tỷ|tỉ|nghìn|ngàn|%))",
    re.IGNORECASE,
)


def _mask_random(match: re.Match[str]) -> str:
    text = match.group(0)
    mixed = any(c.isdigit() for c in text) and any(c.islower() for c in text) and any(c.isupper() for c in text)
    return "[redacted:secret]" if mixed else text


# Order matters: URL credentials before e-mail (password@host looks like an address), recognisable keys before
# the generic rules, digits last.
_RULES: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    (_URL_USERINFO, r"\1[redacted:credentials]@"),
    (_JWT, "[redacted:jwt]"),
    (_AUTH_SCHEME, r"\1 [redacted:token]"),
    (_PREFIXED_KEY, "[redacted:api_key]"),
    (_ASSIGNMENT, r"\1[redacted:secret]"),
    (_LONG_HEX, "[redacted:secret]"),
    (_LONG_RANDOM, _mask_random),
    (_EMAIL, "[redacted:email]"),
    (_PHONE, "[redacted:phone]"),
    (_ID_NUMBER, "[redacted:id_number]"),
)


def redact_text(text: str) -> str:
    """Mask credentials and personal identifiers in ``text`` with ``[redacted:<what>]`` placeholders."""
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def is_sensitive_key(key: str) -> bool:
    """True when a dict key names a credential (``api_key``, ``Authorization``, ``admin_token``...).

    Keys ending in ``_tokens`` (``input_tokens``, ``plan_tokens``) are token counts, not credentials.
    """
    name = key.lower()
    if name.endswith(_COUNT_SUFFIX):
        return False
    return any(part in name for part in _SENSITIVE_KEY_PARTS)


def redact(value: Any) -> Any:
    """Redact a JSON-like value: strings go through ``redact_text``, credential-named keys lose their value.

    Dicts, lists and tuples are rebuilt (the input is not modified); anything else is returned unchanged.
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return {
            key: REDACTED if isinstance(key, str) and is_sensitive_key(key) else redact(item)
            for key, item in mapping.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in cast(list[Any], value)]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in cast(tuple[Any, ...], value))
    return value
