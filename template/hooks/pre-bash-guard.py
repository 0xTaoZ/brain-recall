#!/usr/bin/env python3
"""Example PreToolUse guard for shell commands (Claude Code hook format).

Mechanical checks only; any parse problem allows the command.
Wire it in ~/.claude/settings.json:
  {"hooks": {"PreToolUse": [{"matcher": "Bash",
     "hooks": [{"type": "command", "command": "python3 /path/to/brain/hooks/pre-bash-guard.py"}]}]}}
Clients without an approval prompt can pass --deny-only.
"""
import json
import re
import sys

IDENTITY = "you@example.com"                      # the only author allowed on commits
FORBIDDEN_IN_PUBLIC_TEXT = re.compile(r"do-not-publish|internal-only", re.I)
ASK = [
    (re.compile(r"\bgh\s+pr\s+merge\b"), "Merging a pull request needs explicit approval."),
    (re.compile(r"\b(npm\s+run\s+deploy|wrangler\s+deploy)\b"), "Deployment needs explicit approval."),
]


def answer(decision: str, reason: str) -> None:
    if decision == "ask" and "--deny-only" in sys.argv:
        sys.exit(0)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))
    sys.exit(0)


def main() -> None:
    try:
        command = json.load(sys.stdin)["tool_input"]["command"]
    except Exception:
        sys.exit(0)
    if re.search(r"\bgit\s+commit\b", command):
        author = re.search(r"--author[= ]\"?[^<]*<([^>]+)>", command)
        if author and author.group(1) != IDENTITY:
            answer("deny", f"Commits must use {IDENTITY}.")
    if re.search(r"\b(git\s+commit|gh\s+(pr|issue)\s+(create|edit|comment))\b", command) \
            and FORBIDDEN_IN_PUBLIC_TEXT.search(command):
        answer("deny", "Public text contains a marker that must not be published.")
    for pattern, reason in ASK:
        if pattern.search(command):
            answer("ask", reason)


if __name__ == "__main__":
    main()
