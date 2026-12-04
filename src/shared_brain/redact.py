"""Secret redaction applied before any text reaches the index.

Each rule replaces a match with ``[REDACTED:<rule>]``. Rules are ordered from
most specific to most generic so that a provider token is labelled by its
provider rather than by the generic assignment rule.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
        re.S)),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("url-credentials", re.compile(r"(?<=://)[^/\s:@]{1,64}:[^/\s@]{1,128}(?=@)")),
    ("bearer", re.compile(r"(?i)(?<=\bbearer )[A-Za-z0-9_\-\.=+/]{16,}")),
    ("cookie-header", re.compile(r"(?im)(?<=^cookie: ).+$|(?<=\"cookie\": \")[^\"]+")),
    ("assignment", re.compile(
        r"(?i)(?<![A-Za-z0-9])((?:[A-Za-z0-9]+[_\-])*(?:password|passwd|pass|pwd|secret|token|api[_\-]?key|"
        r"access[_\-]?key|private[_\-]?key|client[_\-]?secret))(\s*[:=]\s*[\"']?)"
        r"([^\s\"',;]{8,})")),
]


@dataclass
class RedactionReport:
    counts: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def redact(text: str) -> tuple[str, RedactionReport]:
    counts: dict[str, int] = {}
    for name, pattern in _RULES:
        if name == "assignment":
            def _sub(m: re.Match[str]) -> str:
                value = m.group(3)
                if value.startswith("[REDACTED:") or _looks_like_placeholder(value):
                    return m.group(0)
                counts[name] = counts.get(name, 0) + 1
                return f"{m.group(1)}{m.group(2)}[REDACTED:{name}]"
            text = pattern.sub(_sub, text)
            continue
        text, n = pattern.subn(f"[REDACTED:{name}]", text)
        if n:
            counts[name] = counts.get(name, 0) + n
    return text, RedactionReport(counts)


_PLACEHOLDER = re.compile(r"^(?:\$\{?[A-Z_]+\}?|<[^>]+>|x{4,}|\*{4,}|\.{3}|your[_\-].*|example.*|changeme|None|null|true|false)$", re.I)


def _looks_like_placeholder(value: str) -> bool:
    if any(c in value for c in "()[]{}%"):      # code expression or format string, not a literal
        return True
    return bool(_PLACEHOLDER.match(value)) or value.isidentifier() and value.islower() and "_" in value
