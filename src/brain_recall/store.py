"""SQLite store: append-only message log plus a trigram FTS5 index.

The trigram tokenizer matches any substring of three or more characters, so
code identifiers, paths, error text and Chinese or Japanese text all match
without a word segmenter. Shorter terms fall back to a LIKE filter.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path    TEXT PRIMARY KEY,
    agent   TEXT NOT NULL,
    offset  INTEGER NOT NULL,
    size    INTEGER NOT NULL,
    state   TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY,
    agent   TEXT NOT NULL,
    session TEXT NOT NULL,
    cwd     TEXT NOT NULL,
    domain  TEXT NOT NULL,
    ts      TEXT NOT NULL,
    role    TEXT NOT NULL,
    path    TEXT NOT NULL,
    line    INTEGER NOT NULL,
    text    TEXT NOT NULL,
    redactions INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session, id);
CREATE INDEX IF NOT EXISTS messages_path ON messages(path);
CREATE TABLE IF NOT EXISTS forgotten (session TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text, content='messages', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
"""


@dataclass
class Hit:
    id: int
    agent: str
    session: str
    cwd: str
    domain: str
    ts: str
    role: str
    path: str
    line: int
    text: str
    score: float


def connect(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def file_state(conn: sqlite3.Connection, path: str) -> tuple[int, int, dict] | None:
    row = conn.execute("SELECT offset, size, state FROM files WHERE path=?", (path,)).fetchone()
    return (row[0], row[1], json.loads(row[2])) if row else None


def save_file_state(conn, path: str, agent: str, offset: int, size: int, state: dict) -> None:
    conn.execute(
        "INSERT INTO files(path, agent, offset, size, state) VALUES (?,?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET offset=excluded.offset, size=excluded.size, state=excluded.state",
        (path, agent, offset, size, json.dumps(state)))


def drop_file(conn, path: str) -> None:
    conn.execute("DELETE FROM messages WHERE path=?", (path,))
    conn.execute("DELETE FROM files WHERE path=?", (path,))


def forgotten(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT session FROM forgotten")}


def forget(conn, session: str, now: str) -> int:
    n = conn.execute("DELETE FROM messages WHERE session=?", (session,)).rowcount
    conn.execute("INSERT OR REPLACE INTO forgotten(session, at) VALUES (?,?)", (session, now))
    return n


_TERM = re.compile(r'"([^"]+)"|(\S+)')


def build_query(query: str) -> tuple[str | None, list[str]]:
    """Split a query into an FTS expression and short LIKE terms.

    Terms of three or more characters become quoted FTS phrases joined by OR,
    so a match on any term counts and BM25 rewards messages matching more of
    them. Shorter terms (two-character Chinese words, ``CI``) are applied as
    LIKE filters only when no long term exists.
    """
    long_terms, short_terms = [], []
    for m in _TERM.finditer(query):
        term = (m.group(1) or m.group(2)).strip()
        if not term:
            continue
        (long_terms if len(term) >= 3 else short_terms).append(term)
    fts = " OR ".join('"' + t.replace('"', '""') + '"' for t in long_terms) or None
    return fts, short_terms


def search(conn, query: str, *, limit: int = 10, agent: str | None = None,
           domains: list[str] | None = None, project: str | None = None,
           since: str | None = None, roles: list[str] | None = None) -> list[Hit]:
    fts, short = build_query(query)
    where, params = [], []
    if agent:
        where.append("m.agent = ?"); params.append(agent)
    if domains:
        where.append("m.domain IN (%s)" % ",".join("?" * len(domains))); params += domains
    if project:
        where.append("m.cwd LIKE ?"); params.append(f"%{project}%")
    if since:
        where.append("m.ts >= ?"); params.append(since)
    if roles:
        where.append("m.role IN (%s)" % ",".join("?" * len(roles))); params += roles
    cols = "m.id, m.agent, m.session, m.cwd, m.domain, m.ts, m.role, m.path, m.line, m.text"
    if fts:
        sql = (f"SELECT {cols}, bm25(messages_fts) AS s FROM messages_fts "
               f"JOIN messages m ON m.id = messages_fts.rowid WHERE messages_fts MATCH ?")
        params = [fts] + params
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " ORDER BY s LIMIT ?"
    else:
        if not short:
            return []
        for term in short:
            where.append("m.text LIKE ?"); params.append(f"%{term}%")
        sql = f"SELECT {cols}, 0.0 AS s FROM messages m WHERE " + " AND ".join(where)
        sql += " ORDER BY m.ts DESC LIMIT ?"
    params.append(limit * 4)
    hits, seen = [], set()
    for row in conn.execute(sql, params):
        hit = Hit(*row)
        key = (hit.session, hit.line, hit.role)   # windows of one message collapse to the best one
        if key in seen:
            continue
        seen.add(key)
        hits.append(hit)
        if len(hits) == limit:
            break
    return hits


def context(conn, hit: Hit, before: int = 1, after: int = 2) -> list[tuple[str, str]]:
    """Neighbouring user/assistant messages from the same session, in order."""
    rows = conn.execute(
        "SELECT * FROM (SELECT id, role, text FROM messages WHERE session=? AND id<? AND role!='tool' "
        "ORDER BY id DESC LIMIT ?) UNION ALL "
        "SELECT id, role, text FROM (SELECT id, role, text FROM messages WHERE session=? AND id>? "
        "AND role!='tool' ORDER BY id LIMIT ?) ORDER BY id",
        (hit.session, hit.id, before, hit.session, hit.id, after)).fetchall()
    return [(r[1], r[2]) for r in rows]
