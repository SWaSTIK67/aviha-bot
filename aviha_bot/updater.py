"""GitHub update checks, fast-forward pulls, and in-place restart."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_SECONDS = 60.0


class UpdateError(RuntimeError):
    """A user-safe explanation of why checking, pulling, or restarting failed."""


@dataclass(frozen=True, slots=True)
class UpdateStatus:
    branch: str
    upstream: str
    local_rev: str
    remote_rev: str
    behind: int
    dirty: bool

    @property
    def available(self) -> bool:
        return self.behind > 0


@dataclass(frozen=True, slots=True)
class PullResult:
    output: str
    local_rev: str


def redact_output(text: str, *, limit: int = 1500) -> str:
    """Strip credentials from git output and keep the useful tail."""
    if not text:
        return ""
    cleaned = re.sub(r"https://[^@\s/]+@", "https://***@", text)
    cleaned = re.sub(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b", "***", cleaned)
    cleaned = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{8,}\b", "***", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > limit:
        cleaned = "…" + cleaned[-limit:]
    return cleaned


class GitUpdater:
    """Small synchronous git wrapper used from Discord slash commands."""

    def __init__(
        self,
        repo_path: str | Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        git_executable: str = "git",
    ) -> None:
        self.repo_path = Path(repo_path)
        self.timeout = timeout
        self.git_executable = git_executable

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env.setdefault("GIT_PAGER", "cat")
        try:
            return subprocess.run(
                [self.git_executable, *args],
                cwd=self.repo_path,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                env=env,
                check=False,
            )
        except FileNotFoundError as exc:
            raise UpdateError("git is not installed on this machine.") from exc
        except subprocess.TimeoutExpired as exc:
            raise UpdateError(
                f"git {args[0] if args else 'command'} timed out after {self.timeout:.0f}s."
            ) from exc

    async def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return await asyncio.to_thread(self._run, *args)

    @staticmethod
    def _require_ok(result: subprocess.CompletedProcess[str], action: str) -> str:
        if result.returncode != 0:
            detail = redact_output(result.stderr or result.stdout)
            suffix = f": {detail}" if detail else "."
            raise UpdateError(f"git {action} failed{suffix}")
        return result.stdout.strip()

    async def check(self) -> UpdateStatus:
        inside = await self._git("rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            raise UpdateError("this bot is not running from a git repository.")

        branch = self._require_ok(
            await self._git("rev-parse", "--abbrev-ref", "HEAD"), "branch lookup"
        )
        dirty = bool(
            self._require_ok(await self._git("status", "--porcelain"), "status check")
        )

        fetch = await self._git("fetch", "--prune", "origin")
        if fetch.returncode != 0:
            detail = redact_output(fetch.stderr or fetch.stdout)
            suffix = f": {detail}" if detail else "."
            raise UpdateError(f"could not fetch from GitHub{suffix}")

        upstream_result = await self._git(
            "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"
        )
        if upstream_result.returncode != 0:
            raise UpdateError(
                "the current branch has no upstream. run "
                "`git branch --set-upstream-to=origin/main` on the VPS first."
            )
        upstream = upstream_result.stdout.strip()

        local_rev = self._require_ok(
            await self._git("rev-parse", "--short", "HEAD"), "local revision lookup"
        )
        remote_rev = self._require_ok(
            await self._git("rev-parse", "--short", "@{u}"), "remote revision lookup"
        )
        count = self._require_ok(
            await self._git("rev-list", "--count", "HEAD..@{u}"), "update count"
        )
        try:
            behind = int(count)
        except ValueError as exc:
            raise UpdateError("could not read the update count from git.") from exc

        return UpdateStatus(
            branch=branch,
            upstream=upstream,
            local_rev=local_rev,
            remote_rev=remote_rev,
            behind=behind,
            dirty=dirty,
        )

    async def pull(self) -> PullResult:
        dirty = self._require_ok(
            await self._git("status", "--porcelain"), "status check"
        )
        if dirty:
            raise UpdateError(
                "the working tree has local changes. commit or stash them before pulling."
            )

        result = await self._git("pull", "--ff-only")
        if result.returncode != 0:
            detail = redact_output(result.stderr or result.stdout)
            suffix = f": {detail}" if detail else "."
            raise UpdateError(f"git pull failed{suffix}")

        local_rev = self._require_ok(
            await self._git("rev-parse", "--short", "HEAD"), "local revision lookup"
        )
        output = redact_output(result.stdout) or "already up to date."
        return PullResult(output=output, local_rev=local_rev)

    def restart(self) -> None:
        """Replace the current Python process with a fresh one in the same checkout."""
        original_argv = getattr(sys, "orig_argv", None)
        if original_argv and len(original_argv) > 1:
            args = [sys.executable, *original_argv[1:]]
        else:
            args = [sys.executable, *sys.argv]
        os.execv(sys.executable, args)
