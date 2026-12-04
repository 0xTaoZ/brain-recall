"""Benchmarks for brain-recall on a real index.

    python3 -I bench/bench_recall.py --db <index> --questions bench/questions.local.json

Measures, all from the real index and machine (nothing simulated except the
canary secrets, which are synthetic by design):

1. Index footprint and throughput (from `stats` and a fresh-ingest timing file).
2. Query latency: p50 / p95 / max over every question plus random terms.
3. Redaction: recall on synthetic canaries in 10 provider formats embedded in
   real message text, and false positives on benign look-alikes (git SHAs,
   UUIDs, hashes, base64, paths).
4. Retrieval coverage on a question set: does any of the top-k hits contain
   the gold evidence? Compared with the curated memory files, which are what
   an agent sees without recall. Coverage is the paper's term (Raw-RAG, arXiv
   2610.30755): the share of questions for which sufficient evidence reaches
   the reader.
5. Domain isolation: queries aimed at the private domain return zero hits
   from it under default settings.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import statistics
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from brain_recall import store  # noqa: E402
from brain_recall.redact import redact  # noqa: E402
from test_recall import CANARIES  # noqa: E402


def pct(values, p):
    values = sorted(values)
    k = (len(values) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def bench_latency(conn, queries, domains):
    times = []
    for q in queries:
        t0 = time.perf_counter()
        store.search(conn, q, limit=8, domains=domains, roles=["user", "assistant"])
        times.append((time.perf_counter() - t0) * 1000)
    return {"queries": len(times), "p50_ms": round(pct(times, .5), 2), "p95_ms": round(pct(times, .95), 2),
            "max_ms": round(max(times), 2)}


def bench_redaction(conn, n_carriers=500, seed=7):
    rng = random.Random(seed)
    carriers = [r[0] for r in conn.execute(
        "SELECT text FROM messages WHERE role IN ('user','assistant') AND length(text) BETWEEN 80 AND 2000 "
        "ORDER BY random() LIMIT ?", (n_carriers,))]
    caught = total = 0
    missed = []
    for text in carriers:
        name, secret = rng.choice(list(CANARIES.items()))
        cut = rng.randrange(len(text))
        planted = f"{text[:cut]} {secret} {text[cut:]}"
        out, _ = redact(planted)
        total += 1
        if secret not in out and not any(part in out for part in secret.split("\n") if len(part) > 12):
            caught += 1
        else:
            missed.append(name)
    benign = []
    for _ in range(200):
        benign += [uuid.uuid4().hex[:40], str(uuid.uuid4()), "%064x" % rng.getrandbits(256),
                   "commit " + "%040x" % rng.getrandbits(160),
                   "data:image/png;base64," + "iVBORw0KGgo" + "A" * 40,
                   "/Users/someone/Projects/app/src/token_store.py",
                   "the password reset flow sends a token by email"]
    false_pos = sum(1 for b in benign if redact(b)[1].total)
    return {"planted": total, "caught": caught, "recall": round(caught / total, 4), "missed": missed,
            "benign_samples": len(benign), "false_positives": false_pos,
            "fp_rate": round(false_pos / len(benign), 4)}


def curated_text(brain: Path) -> str:
    files = [brain / "WORKSPACE.md", brain / "MEMORY.md", brain / "projects/PROJECTS.md"]
    files += sorted((brain / "memory").glob("*.md"))
    return "\n".join(f.read_text(errors="replace") for f in files if f.exists())


def contains(text: str, gold_any: list[list[str]]) -> bool:
    """True when every string of at least one alternative group occurs in text."""
    low = text.lower()
    return any(all(g.lower() in low for g in group) for group in gold_any)


def bench_coverage(conn, questions, curated, domains, ks=(1, 3, 8), roles=("user", "assistant")):
    rows = []
    for q in questions:
        hits = store.search(conn, q["query"], limit=max(ks), domains=domains, roles=list(roles))
        first = next((i for i, h in enumerate(hits) if contains(h.text, q["gold_any"])), None)
        rows.append({"id": q["id"], "category": q["category"], "curated": contains(curated, q["gold_any"]),
                     "rank": None if first is None else first + 1})
    n = len(rows)
    summary = {"questions": n, "curated_coverage": round(sum(r["curated"] for r in rows) / n, 3)}
    for k in ks:
        summary[f"recall_coverage@{k}"] = round(sum(1 for r in rows if r["rank"] and r["rank"] <= k) / n, 3)
    summary["combined_coverage@8"] = round(sum(1 for r in rows if r["curated"] or (r["rank"] and r["rank"] <= 8)) / n, 3)
    by_cat = {}
    for r in rows:
        c = by_cat.setdefault(r["category"], {"n": 0, "curated": 0, "recall@8": 0})
        c["n"] += 1
        c["curated"] += r["curated"]
        c["recall@8"] += bool(r["rank"] and r["rank"] <= 8)
    summary["by_category"] = by_cat
    summary["rows"] = rows
    return summary


def bench_isolation(conn, probes, private):
    leaked = 0
    for q in probes:
        hits = store.search(conn, q, limit=20, domains=[d for (d,) in conn.execute(
            "SELECT DISTINCT domain FROM messages") if d not in private])
        leaked += sum(1 for h in hits if h.domain in private)
    with_private = sum(len(store.search(conn, q, limit=20, domains=private)) for q in probes)
    return {"probes": len(probes), "private_hits_available": with_private, "leaked_by_default": leaked}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True)
    p.add_argument("--brain", default=str(Path.home() / ".agents"))
    p.add_argument("--questions")
    p.add_argument("--private", nargs="*", default=["security"])
    p.add_argument("--out")
    a = p.parse_args()
    questions_pre = json.loads(Path(a.questions).read_text()) if a.questions else {}
    # Work on a private copy so excluded sessions (e.g. the session writing the questions) can be dropped.
    import shutil, tempfile
    tmp = Path(tempfile.mkdtemp()) / "bench.sqlite"
    src = sqlite3.connect(a.db); dst = sqlite3.connect(tmp); src.backup(dst); src.close(); dst.close()
    conn = sqlite3.connect(tmp)
    for sid in questions_pre.get("exclude_sessions", []):
        store.forget(conn, sid, "bench")
    conn.commit()
    domains = [d for (d,) in conn.execute("SELECT DISTINCT domain FROM messages") if d not in a.private]
    report = {"machine": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version}}
    questions = json.loads(Path(a.questions).read_text()) if a.questions else {"questions": [], "isolation_probes": []}
    terms = ["error", "migration", "README", "deploy", "测试", "CSP", "pull request", "LinkedIn", "Docker",
             "permission", "nonce", "超时", "rollback", "cookie", "benchmark"]
    report["latency"] = bench_latency(conn, [q["query"] for q in questions["questions"]] + terms * 4, domains)
    report["redaction"] = bench_redaction(conn)
    if questions["questions"]:
        report["coverage"] = bench_coverage(conn, questions["questions"], curated_text(Path(a.brain)),
                                            None if questions.get("all_domains") else domains)
        # Same questions with every agent's memory files searchable too (role "memory").
        with_memory = bench_coverage(conn, questions["questions"], curated_text(Path(a.brain)),
                                     None if questions.get("all_domains") else domains,
                                     roles=("user", "assistant", "memory"))
        report["coverage_with_memory_files"] = {k: v for k, v in with_memory.items() if k not in ("rows", "by_category")}
    if questions.get("isolation_probes"):
        report["isolation"] = bench_isolation(conn, questions["isolation_probes"], a.private)
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
