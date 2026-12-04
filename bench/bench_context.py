"""Context cost of answering from history: recall hits vs the alternatives.

    python3 -I bench/bench_context.py --db <index> --questions bench/questions.local.json \
        [--always ~/brain/AGENTS.md ~/brain/memory/MEMORY.md]

For every question whose evidence recall finds, compares the tokens an agent
must put in its context to get that evidence:

- recall: the top-k hits exactly as `brain-recall search` prints them
  (header + up to --chars characters per hit); the question only counts if the
  gold evidence survives that truncation.
- session: re-reading the whole past session that holds the evidence (the
  usual fallback when an agent "remembers" which session it was).
- history: putting all indexed history in context (the long-context approach).

It also reports the size of the always-loaded rule files, the fixed cost every
session pays before any work starts.

Token counts are estimates: ASCII characters / 4 plus one token per non-ASCII
character (CJK text is close to one token per character). The ratios matter,
not the absolute values.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from brain_recall import store  # noqa: E402

OVERLAP = 200


def tokens(text: str) -> int:
    ascii_n = sum(1 for c in text if ord(c) < 128)
    return ascii_n // 4 + (len(text) - ascii_n)


def contains(text: str, gold_any: list[list[str]]) -> bool:
    low = text.lower()
    return any(all(g.lower() in low for g in group) for group in gold_any)


def printed(hits, chars: int) -> str:
    out = []
    for i, h in enumerate(hits, 1):
        body = h.text if len(h.text) <= chars else h.text[:chars] + " …"
        out.append(f"[{i}] {h.ts[:16]}  {h.agent}/{h.domain}  {h.role}  {h.path}:{h.line}\n"
                   f"    cwd: {h.cwd}\n    {body}")
    return "\n\n".join(out)


def session_tokens(conn, session: str) -> int:
    total = 0
    for (_line, n, chars) in conn.execute(
            "SELECT line, COUNT(*), SUM(LENGTH(text)) FROM messages WHERE session = ? GROUP BY path, line, role",
            (session,)):
        total += chars - OVERLAP * (n - 1)
    rows = conn.execute("SELECT text FROM messages WHERE session = ?", (session,)).fetchall()
    ratio = tokens("".join(t for (t,) in rows)) / max(1, sum(len(t) for (t,) in rows))
    return int(total * ratio)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True)
    p.add_argument("--questions", required=True)
    p.add_argument("--always", nargs="*", default=[])
    p.add_argument("-k", type=int, default=8)
    p.add_argument("--chars", type=int, default=600)
    a = p.parse_args()
    qs = json.loads(Path(a.questions).read_text())

    tmp = Path(tempfile.mkdtemp()) / "bench.sqlite"
    src = sqlite3.connect(a.db); dst = sqlite3.connect(tmp); src.backup(dst); src.close(); dst.close()
    conn = sqlite3.connect(tmp)
    for sid in qs.get("exclude_sessions", []):
        store.forget(conn, sid, "bench")
    conn.commit()

    history_text_tokens = 0
    for (t,) in conn.execute("SELECT text FROM messages"):
        history_text_tokens += tokens(t)
    windows = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    distinct = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM messages GROUP BY path, line, role)").fetchone()[0]
    history = history_text_tokens - (windows - distinct) * OVERLAP // 3

    rows = []
    for q in qs["questions"]:
        hits = store.search(conn, q["query"], limit=a.k, roles=["user", "assistant"])
        out = printed(hits, a.chars)
        if not contains(out, q["gold_any"]):
            continue
        gold = next(h for h in hits if contains(h.text, q["gold_any"]))
        rows.append({"id": q["id"], "recall": tokens(out), "session": session_tokens(conn, gold.session)})

    always = {Path(f).name: tokens(Path(f).expanduser().read_text(errors="replace"))
              for f in a.always if Path(f).expanduser().exists()}
    med = lambda key: int(statistics.median(r[key] for r in rows))  # noqa: E731
    report = {
        "questions": len(qs["questions"]),
        "answered_after_truncation": len(rows),
        "k": a.k, "chars_per_hit": a.chars,
        "median_tokens": {"recall": med("recall"), "session": med("session"), "history": history},
        "max_recall_tokens": max(r["recall"] for r in rows),
        "median_ratio_session_over_recall": round(statistics.median(r["session"] / r["recall"] for r in rows), 1),
        "history_over_median_recall": round(history / med("recall")),
        "always_loaded_tokens": always,
        "always_loaded_total": sum(always.values()),
    }
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
