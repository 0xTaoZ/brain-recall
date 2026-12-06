"""Turn agent session logs into plain messages.

Each parser reads one JSONL file from a byte offset and yields ``Message``
records. Only complete lines are consumed; the returned offset points just
past the last complete line, so an append-only log can be read incrementally.

What is kept: what the user typed, what the assistant answered, and one short
line per tool call (tool name plus its main argument). Tool output, thinking
blocks and injected system or instruction text are dropped: they are large,
often copied from untrusted pages, and rarely what a later question needs.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

_INJECTED = re.compile(
    r"<(system-reminder|INSTRUCTIONS|environment_context|user_instructions|command-[a-z-]+|"
    r"local-command-[a-z-]+|task-notification)(?:\s[^>]*)?>.*?</\1>",
    re.S)
_CODEX_PREAMBLE = ("# AGENTS.md instructions", "<environment_context>", "<user_instructions>")


@dataclass
class Message:
    agent: str
    session: str
    cwd: str
    ts: str
    role: str          # user | assistant | tool
    line: int          # 1-based line number in the source file
    text: str


# Client-generated context replays (compaction digests, resumed-session summaries).
# They repeat earlier turns, so indexing them would duplicate every hit.
_LOG_MARKERS = re.compile(r'"(?:parentUuid|requestId|serverClassifierRequest|sessionId|toolUseID)"')
_REPLAY_PREFIXES = ("# Prior context digest", "This session is being continued from a previous conversation")


def clean(text: str) -> str:
    if text.lstrip().startswith(_REPLAY_PREFIXES):
        return ""
    if len(_LOG_MARKERS.findall(text[:20000])) > 3:   # a pasted agent log, not something a person wrote
        return ""
    text = _INJECTED.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def windows(text: str, size: int = 2000, overlap: int = 200) -> list[str]:
    """Split long text into overlapping character windows (Raw-RAG style chunking)."""
    if len(text) <= size:
        return [text]
    step = size - overlap
    return [text[i:i + size] for i in range(0, len(text) - overlap, step)]


def _tool_line(name: str, args: object) -> str:
    target = ""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            target = args
    if isinstance(args, dict):
        for key in ("command", "cmd", "file_path", "path", "pattern", "query", "url", "skill",
                    "description", "prompt"):
            value = args.get(key)
            if value:
                target = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                break
    target = " ".join(str(target).split())[:240]
    return f"[{name}] {target}".rstrip()


def _read_lines(path: Path, offset: int) -> Iterator[tuple[int, int, str]]:
    """Yield (line_number, end_offset, text) for complete lines after offset."""
    with path.open("rb") as fh:
        line_no = 0
        if offset:
            # Count lines before the offset so line numbers stay stable.
            remaining = offset
            while remaining > 0:
                chunk = fh.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                line_no += chunk.count(b"\n")
                remaining -= len(chunk)
        pos = offset
        for raw in fh:
            if not raw.endswith(b"\n"):
                return
            pos += len(raw)
            line_no += 1
            yield line_no, pos, raw.decode("utf-8", "replace")


def parse_claude(path: Path, offset: int = 0) -> tuple[list[Message], int]:
    out: list[Message] = []
    end = offset
    session = path.stem
    for line_no, pos, raw in _read_lines(path, offset):
        end = pos
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        kind = rec.get("type")
        if kind not in ("user", "assistant"):
            continue
        msg = rec.get("message") or {}
        content = msg.get("content")
        cwd = rec.get("cwd") or ""
        ts = rec.get("timestamp") or ""
        session = rec.get("sessionId") or session
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
        texts, tools = [], []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                texts.append(block.get("text") or "")
            elif btype == "tool_use":
                tools.append(_tool_line(block.get("name", "tool"), block.get("input")))
        text = clean("\n".join(texts))
        if text:
            out.append(Message("claude", session, cwd, ts, kind, line_no, text))
        for t in tools:
            out.append(Message("claude", session, cwd, ts, "tool", line_no, t))
    return out, end


def parse_codex(path: Path, offset: int = 0, state: dict | None = None) -> tuple[list[Message], int]:
    """Codex rollout files. ``state`` carries session id and cwd across calls."""
    state = state if state is not None else {}
    out: list[Message] = []
    end = offset
    for line_no, pos, raw in _read_lines(path, offset):
        end = pos
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        payload = rec.get("payload") or {}
        kind = rec.get("type")
        ts = rec.get("timestamp") or ""
        if kind == "session_meta":
            state["session"] = payload.get("session_id") or payload.get("id") or path.stem
            state["cwd"] = payload.get("cwd") or state.get("cwd", "")
            continue
        if kind == "turn_context":
            state["cwd"] = payload.get("cwd") or state.get("cwd", "")
            continue
        if kind != "response_item":
            continue
        session = state.get("session", path.stem)
        cwd = state.get("cwd", "")
        ptype = payload.get("type")
        if ptype == "message" and payload.get("role") in ("user", "assistant"):
            parts = [c.get("text", "") for c in payload.get("content") or []
                     if isinstance(c, dict) and c.get("type") in ("input_text", "output_text", "text")]
            text = "\n".join(parts)
            if payload["role"] == "user" and text.lstrip().startswith(_CODEX_PREAMBLE):
                continue
            text = clean(text)
            if text:
                out.append(Message("codex", session, cwd, ts, payload["role"], line_no, text))
        elif ptype in ("function_call", "custom_tool_call", "local_shell_call"):
            args = payload.get("arguments") or payload.get("input") or payload.get("action")
            out.append(Message("codex", session, cwd, ts, "tool", line_no,
                               _tool_line(payload.get("name", "shell"), args)))
    return out, end


def _env_dir(var: str, default: Path) -> Path:
    raw = os.environ.get(var, "").strip()
    return Path(raw).expanduser() if raw else default


def sources() -> dict[str, tuple[Path, str, object]]:
    """Session log roots, respecting CLAUDE_CONFIG_DIR and CODEX_HOME."""
    home = Path.home()
    return {
        "claude": (_env_dir("CLAUDE_CONFIG_DIR", home / ".claude") / "projects", "*/*.jsonl", parse_claude),
        "codex": (_env_dir("CODEX_HOME", home / ".codex") / "sessions", "**/rollout-*.jsonl", parse_codex),
    }


SOURCES = sources()
