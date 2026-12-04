"""Map a session's working directory to a brain domain.

A domain folder lists its repositories as symlinks under ``<domain>/repos``.
A session belongs to the domain whose folder, or one of whose linked
repositories, contains the session's working directory. Longest match wins.
"""

from __future__ import annotations

import os
from pathlib import Path


class DomainMap:
    """``aliases`` rewrites old path prefixes (a renamed home folder, a moved
    checkout) before matching; ``extra`` maps further paths to a domain."""

    def __init__(self, domains_root: Path | None, aliases: dict[str, str] | None = None,
                 extra: dict[str, str] | None = None):
        self.prefixes: list[tuple[str, str]] = []
        self.aliases = sorted((aliases or {}).items(), key=lambda a: len(a[0]), reverse=True)
        for path, name in (extra or {}).items():
            self._add(Path(path).expanduser(), name)
        if domains_root and domains_root.is_dir():
            for domain in sorted(p for p in domains_root.iterdir() if p.is_dir()):
                self._add(domain, domain.name)
                repos = domain / "repos"
                if repos.is_dir():
                    # Links may sit directly in repos/ or one level down (repos/upstream/x).
                    for entry in repos.iterdir():
                        if entry.is_symlink() or not entry.is_dir():
                            self._add(entry, domain.name)
                        else:
                            for link in entry.iterdir():
                                self._add(link, domain.name)
        self.prefixes.sort(key=lambda p: len(p[0]), reverse=True)

    def _unalias(self, cwd: str) -> str:
        for old, new in self.aliases:
            if cwd == old or cwd.startswith(old.rstrip("/") + "/"):
                return new.rstrip("/") + cwd[len(old.rstrip("/")):]
        return cwd

    def _add(self, path: Path, name: str) -> None:
        for candidate in {str(path), os.path.realpath(path)}:
            self.prefixes.append((candidate.rstrip("/") + "/", name))

    def domain_for(self, cwd: str) -> str:
        if not cwd:
            return "none"
        cwd = self._unalias(cwd)
        probe = cwd.rstrip("/") + "/"
        real = os.path.realpath(cwd).rstrip("/") + "/" if os.path.exists(cwd) else probe
        for prefix, name in self.prefixes:
            if probe.startswith(prefix) or real.startswith(prefix):
                return name
        return "none"
