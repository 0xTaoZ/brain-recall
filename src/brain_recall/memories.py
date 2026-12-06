"""Find and index the memory files other agents already keep.

Each client has its own store: Claude Code auto-memory folders, Codex
`~/.codex/memories`, Gemini's `GEMINI.md`, OpenCode and Cursor rule files.
These are indexed into the evidence layer as role `memory`, so one search
covers them next to the session logs. They are never copied into the rule
layer: promoting a fact there stays a human decision.

Memory files change in place, unlike append-only logs, so a changed file is
re-indexed whole.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
MAX_BYTES = 5_000_000
CHUNK = 2000

def _env_dir(var: str, default: Path) -> Path:
    raw = os.environ.get(var, "").strip()
    return Path(raw).expanduser() if raw else default


def _default_stores() -> list[tuple[str, Path, str]]:
    home = Path.home()
    claude = _env_dir("CLAUDE_CONFIG_DIR", home / ".claude")
    codex = _env_dir("CODEX_HOME", home / ".codex")
    gemini = _env_dir("GEMINI_CLI_HOME", home / ".gemini")
    xdg_cfg = _env_dir("XDG_CONFIG_HOME", home / ".config")
    return [
        ("claude-memory", claude / "projects", "*/memory/**/*.md"),
        ("claude-rules", claude, "CLAUDE.md"),
        ("codex-memory", codex / "memories", "**/*.md"),
        ("codex-rules", codex, "AGENTS.md"),
        ("gemini-memory", gemini, "GEMINI.md"),
        ("opencode-rules", xdg_cfg / "opencode", "AGENTS.md"),
        ("cursor-rules", home / ".cursor" / "rules", "**/*.mdc"),
    ]


# (label, root, glob) — label becomes the `agent` column, e.g. codex-memory.
DEFAULT_STORES = _default_stores()
_INITIAL_STORES = DEFAULT_STORES


@dataclass
class MemoryFile:
    label: str
    path: Path          # resolved real path
    size: int
    mtime: float


def stores(extra: dict | None = None) -> list[tuple[str, Path, str]]:
    """Default stores plus `[memory_stores]` from the config: label = "root::glob"."""
    out = _default_stores() if DEFAULT_STORES is _INITIAL_STORES else list(DEFAULT_STORES)
    for label, spec in (extra or {}).items():
        root, _, pattern = spec.partition("::")
        out.append((label, Path(root).expanduser(), pattern or "**/*.md"))
    return out


def detect(extra: dict | None = None) -> list[MemoryFile]:
    """Every memory file on this machine, once per real path (symlinked folders collapse)."""
    seen: dict[str, MemoryFile] = {}
    for label, root, pattern in stores(extra):
        if not root.is_dir():
            continue
        for p in root.glob(pattern):
            if any(part.startswith(".") for part in p.relative_to(root).parts[:-1]):
                continue                    # .git, .omx and other tool folders
            real = Path(os.path.realpath(p))
            if real.suffix not in (".md", ".mdc", ".txt") or not real.is_file():
                continue
            st = real.stat()
            if st.st_size == 0 or st.st_size > MAX_BYTES or str(real) in seen:
                continue
            seen[str(real)] = MemoryFile(label, real, st.st_size, st.st_mtime)
    return sorted(seen.values(), key=lambda m: (m.label, str(m.path)))


def chunks(text: str, size: int = CHUNK) -> list[tuple[int, str]]:
    """Split on line boundaries into ~size-character pieces: (first line number, text)."""
    out, buf, start, n = [], [], 1, 0
    for i, line in enumerate(text.splitlines(), 1):
        if buf and n + len(line) > size:
            out.append((start, "\n".join(buf)))
            buf, n, start = [], 0, i
        while len(line) > size:             # one very long line: hard cut
            out.append((i, line[:size]))
            line = line[size:]
        buf.append(line)
        n += len(line) + 1
    if "".join(buf).strip():
        out.append((start, "\n".join(buf)))
    return [(ln, t) for ln, t in out if t.strip()]


def session_id(m: MemoryFile) -> str:
    return f"{m.label}:{m.path}"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()
