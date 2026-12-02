"""Credential detection for text that may reach the model (Milestone 3 readiness gate).

User-supplied planning text (requirement, revision instruction, policy notes, schema descriptions)
that looks like it contains a credential is **rejected** before any model call, so a pasted
connection string or key is never transmitted. Retrieved document excerpts cannot be rejected
(the user did not type them), so suspected credentials there are **redacted** before they are
placed in the prompt or stored as citation excerpts.

This is a best-effort pattern check, not a confidentiality guarantee: it catches common credential
shapes and cannot recognise every secret or every piece of sensitive business information.
"""

from __future__ import annotations

import re

REDACTED = "[redacted credential]"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "uri_with_password",
        re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@'\"]{1,128}:[^\s@/'\"]{1,256}@", re.I),
    ),
    (
        "assigned_secret",
        re.compile(
            r"\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?key|access[_-]?token|"
            r"auth[_-]?token|client[_-]?secret|private[_-]?key)\b\s*[:=]\s*['\"]?[^\s'\",;]{4,}",
            re.I,
        ),
    ),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    (
        "api_token",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|"
            r"xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})\b"
        ),
    ),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
)


def find_credential(text: str | None) -> str | None:
    """The kind of the first suspected credential in ``text``, or None."""
    if not text:
        return None
    for kind, pattern in _PATTERNS:
        if pattern.search(text):
            return kind
    return None


def redact_credentials(text: str) -> tuple[str, int]:
    """Replace suspected credentials; returns the new text and the number of replacements."""
    total = 0
    for _, pattern in _PATTERNS:
        text, count = pattern.subn(REDACTED, text)
        total += count
    return text, total
