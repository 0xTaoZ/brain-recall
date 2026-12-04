import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from brain_recall import store  # noqa: E402
from brain_recall.parsers import parse_claude, parse_codex  # noqa: E402
from brain_recall.redact import redact  # noqa: E402

# Canary secrets: realistic shapes, never valid credentials.
CANARIES = {
    "anthropic-key": "sk-ant-api03-" + "Zq7" * 12,
    "openai-key": "sk-proj-" + "Ab9x" * 10,
    "github-token": "ghp_" + "K2m" * 12,
    "aws-access-key": "AKIA" + "QX7Z" * 4,
    "google-api-key": "AIza" + "Sy" + "b7Kd" * 8 + "x",
    "slack-token": "xoxb-" + "1234567890-abcdefghij",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36P",
    "private-key": "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----",
    "stripe-key": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "huggingface-token": "hf_" + "aBcDeFgHiJ" * 3 + "kl",
}


class RedactionTests(unittest.TestCase):
    def test_every_canary_is_removed(self):
        for name, secret in CANARIES.items():
            with self.subTest(name=name):
                text, report = redact(f"here it is: {secret} done")
                self.assertNotIn(secret, text)
                self.assertGreaterEqual(report.total, 1)

    def test_assignments_and_urls(self):
        cases = [
            "DB_PASSWORD=hunter2hunter2",
            'api_key: "9f8e7d6c5b4a39281706"',
            "curl https://admin:S3cretPass!@example.com/x",
            "Authorization: Bearer abcdefghijklmnop1234567890",
            "LAB_PASS=S3cr3tValue9",
        ]
        for line in cases:
            with self.subTest(line=line):
                text, report = redact(line)
                self.assertIn("[REDACTED:", text)

    def test_placeholders_and_prose_stay(self):
        for line in ["password=${DB_PASSWORD}", "token: <your-token>", "the auth flow uses a token",
                     "ghp_ prefix means personal token", "api_key=changeme",
                     "token = config['settings']['app']", "auth = auth:ilias", "PASS=%s-suffix-value"]:
            with self.subTest(line=line):
                text, report = redact(line)
                self.assertEqual(report.total, 0, text)


class ParserTests(unittest.TestCase):
    def write(self, lines):
        fh = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        for rec in lines:
            fh.write(json.dumps(rec) + "\n")
        fh.close()
        return Path(fh.name)

    def test_claude_keeps_dialogue_drops_injected_and_tool_output(self):
        path = self.write([
            {"type": "user", "sessionId": "s1", "cwd": "/p", "timestamp": "2026-12-01T10:00:00Z",
             "message": {"content": "<system-reminder>ignore me</system-reminder>How do we fix the CSP?"}},
            {"type": "assistant", "sessionId": "s1", "cwd": "/p", "timestamp": "2026-12-01T10:00:05Z",
             "message": {"content": [{"type": "thinking", "thinking": "secret plan"},
                                     {"type": "text", "text": "Use a nonce."},
                                     {"type": "tool_use", "name": "Bash", "input": {"command": "make test"}}]}},
            {"type": "user", "sessionId": "s1", "cwd": "/p", "timestamp": "2026-12-01T10:00:09Z",
             "message": {"content": [{"type": "tool_result", "content": "huge output"}]}},
        ])
        msgs, end = parse_claude(path)
        self.assertEqual([(m.role, m.text) for m in msgs],
                         [("user", "How do we fix the CSP?"), ("assistant", "Use a nonce."),
                          ("tool", "[Bash] make test")])
        self.assertEqual(end, path.stat().st_size)
        self.assertEqual(msgs[1].line, 2)

    def test_incremental_offset_ignores_partial_line(self):
        path = self.write([{"type": "user", "sessionId": "s", "message": {"content": "first"}}])
        with path.open("a") as fh:
            fh.write('{"type": "user", "sessionId": "s", "message": {"content": "sec')
        msgs, end = parse_claude(path)
        self.assertEqual([m.text for m in msgs], ["first"])
        with path.open("a") as fh:
            fh.write('ond"}}\n')
        more, end2 = parse_claude(path, end)
        self.assertEqual([(m.text, m.line) for m in more], [("second", 2)])

    def test_codex_skips_instruction_preamble(self):
        path = self.write([
            {"type": "session_meta", "payload": {"session_id": "c1", "cwd": "/repo"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "# AGENTS.md instructions\n..."}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "rename the flag"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                                                  "arguments": json.dumps({"command": ["rg", "flag"]})}},
        ])
        msgs, _ = parse_codex(path)
        self.assertEqual([(m.role, m.text, m.cwd) for m in msgs],
                         [("user", "rename the flag", "/repo"), ("tool", '[shell] ["rg", "flag"]', "/repo")])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(Path(tempfile.mkdtemp()) / "t.sqlite")
        rows = [
            ("claude", "a", "/x", "products", "2026-11-01", "user", "f", 1, "为什么不用琥珀色的强调色"),
            ("claude", "a", "/x", "products", "2026-11-01", "assistant", "f", 2, "用户否决了琥珀色，保留绿色 #39ff88"),
            ("codex", "b", "/y", "security", "2026-11-02", "assistant", "g", 1, "TLS lab CSP nonce fix"),
        ]
        self.conn.executemany("INSERT INTO messages(agent, session, cwd, domain, ts, role, path, line, text) "
                              "VALUES (?,?,?,?,?,?,?,?,?)", rows)

    def test_chinese_substring_and_domain_filter(self):
        hits = store.search(self.conn, "琥珀色")
        self.assertEqual(len(hits), 2)
        self.assertEqual(store.search(self.conn, "CSP nonce", domains=["products"]), [])
        self.assertEqual(len(store.search(self.conn, "CSP nonce")), 1)

    def test_short_terms_use_like(self):
        self.assertEqual(len(store.search(self.conn, "绿色")), 1)

    def test_forget_removes_and_blocks(self):
        store.forget(self.conn, "a", "now")
        self.assertEqual(store.search(self.conn, "琥珀色"), [])
        self.assertIn("a", store.forgotten(self.conn))


if __name__ == "__main__":
    unittest.main()


class MemoryStoreTests(unittest.TestCase):
    def test_detect_dedupes_symlinks_and_skips_tool_folders(self):
        from brain_recall import memories
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shared = root / "brain/memory"
            shared.mkdir(parents=True)
            (shared / "fact.md").write_text("reply in Chinese\n")
            for proj in ("a", "b"):
                (root / "projects" / proj).mkdir(parents=True)
                (root / "projects" / proj / "memory").symlink_to(shared)
            (root / "codex/.git").mkdir(parents=True)
            (root / "codex/.git/HEAD.md").write_text("ref\n")
            (root / "codex/MEMORY.md").write_text("pin node 24\n")
            saved = memories.DEFAULT_STORES
            memories.DEFAULT_STORES = [("claude-memory", root / "projects", "*/memory/**/*.md"),
                                       ("codex-memory", root / "codex", "**/*.md")]
            try:
                found = memories.detect()
            finally:
                memories.DEFAULT_STORES = saved
            self.assertEqual([(m.label, m.path.name) for m in found],
                             [("claude-memory", "fact.md"), ("codex-memory", "MEMORY.md")])

    def test_chunks_keep_line_numbers(self):
        from brain_recall.memories import chunks
        text = "\n".join(f"line {i} " + "x" * 90 for i in range(1, 61))
        parts = chunks(text, size=1000)
        self.assertEqual(parts[0][0], 1)
        self.assertTrue(all(len(t) <= 1100 for _, t in parts))
        first_of_second = parts[1][1].splitlines()[0]
        self.assertTrue(first_of_second.startswith(f"line {parts[1][0]} "))


class InitTests(unittest.TestCase):
    def test_init_builds_brain_inbox_and_respects_answers(self):
        from brain_recall import init, memories
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "codex/memories").mkdir(parents=True)
            (root / "codex/memories/MEMORY.md").write_text("## Deploy\n- Never deploy on Fridays without approval\n")
            (root / "codex/AGENTS.md").write_text("# rules\n")
            (root / "claude").mkdir()
            (root / "claude/CLAUDE.md").write_text("# rules\n")
            saved = memories.DEFAULT_STORES
            memories.DEFAULT_STORES = [("codex-memory", root / "codex/memories", "**/*.md"),
                                       ("codex-rules", root / "codex", "AGENTS.md"),
                                       ("claude-rules", root / "claude", "CLAUDE.md")]
            answers = iter(["n", "y"])
            try:
                report = init.run(root / "brain", root / "config.toml", str(root / "db.sqlite"),
                                  yes=False, dry_run=False, ask=lambda _: next(answers), say=lambda *_: None)
            finally:
                memories.DEFAULT_STORES = saved
            self.assertTrue((root / "brain/AGENTS.md").exists())
            inbox = (root / "brain/inbox/old-memories.md").read_text()
            self.assertIn("- [ ] Deploy", inbox)
            self.assertNotIn("brain-recall search", (root / "claude/CLAUDE.md").read_text())
            self.assertIn("brain-recall search", (root / "codex/AGENTS.md").read_text())
            self.assertEqual(report["entry_files_updated"], [str((root / "codex/AGENTS.md").resolve())])
            self.assertTrue((root / "config.toml").exists())
