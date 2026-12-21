import asyncio
import subprocess

import pytest

from aviha_bot.updater import GitUpdater, UpdateError, redact_output


def completed(args, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, code, stdout=stdout, stderr=stderr)


class FakeGitUpdater(GitUpdater):
    def __init__(self, results):
        super().__init__(".", timeout=5)
        self.results = list(results)
        self.calls = []

    def _run(self, *args):
        self.calls.append(args)
        if not self.results:
            raise AssertionError(f"unexpected git call: {args}")
        return self.results.pop(0)


def test_redact_output_removes_tokens_and_credentials():
    text = (
        "remote: https://user:ghp_secret@example.com/repo.git\n"
        "token ghp_abcdefghijklmnopqrstuvwxyz123456 and github_pat_abc123_def456"
    )
    cleaned = redact_output(text)
    assert "ghp_secret" not in cleaned
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in cleaned
    assert "github_pat_abc123_def456" not in cleaned
    assert "https://***@example.com/repo.git" in cleaned


def test_check_reports_behind_commits_and_dirty_state():
    updater = FakeGitUpdater(
        [
            completed([], stdout="true\n"),
            completed([], stdout="main\n"),
            completed([], stdout=" M aviha_bot/bot.py\n"),
            completed([], stdout=""),
            completed([], stdout="origin/main\n"),
            completed([], stdout="abc1234\n"),
            completed([], stdout="def5678\n"),
            completed([], stdout="3\n"),
        ]
    )
    status = asyncio.run(updater.check())
    assert status.branch == "main"
    assert status.upstream == "origin/main"
    assert status.local_rev == "abc1234"
    assert status.remote_rev == "def5678"
    assert status.behind == 3
    assert status.dirty is True
    assert status.available is True
    assert updater.calls[0] == ("rev-parse", "--is-inside-work-tree")
    assert updater.calls[3] == ("fetch", "--prune", "origin")


def test_check_requires_git_repo_and_upstream():
    not_repo = FakeGitUpdater([completed([], code=128, stderr="not a git repository")])
    with pytest.raises(UpdateError, match="not running from a git repository"):
        asyncio.run(not_repo.check())

    no_upstream = FakeGitUpdater(
        [
            completed([], stdout="true\n"),
            completed([], stdout="main\n"),
            completed([], stdout=""),
            completed([], stdout=""),
            completed([], code=128, stderr="no upstream configured"),
        ]
    )
    with pytest.raises(UpdateError, match="no upstream"):
        asyncio.run(no_upstream.check())


def test_pull_refuses_dirty_tree_and_returns_new_revision():
    dirty = FakeGitUpdater([completed([], stdout=" M README.md\n")])
    with pytest.raises(UpdateError, match="local changes"):
        asyncio.run(dirty.pull())
    assert dirty.calls == [("status", "--porcelain")]

    clean = FakeGitUpdater(
        [
            completed([], stdout=""),
            completed([], stdout="Fast-forward\n aviha_bot/bot.py | 2 +-\n"),
            completed([], stdout="def5678\n"),
        ]
    )
    result = asyncio.run(clean.pull())
    assert result.local_rev == "def5678"
    assert "Fast-forward" in result.output
    assert clean.calls[1] == ("pull", "--ff-only")


def test_pull_failure_is_redacted():
    updater = FakeGitUpdater(
        [
            completed([], stdout=""),
            completed(
                [],
                code=1,
                stderr="fatal: could not read from https://user:ghp_secret@github.com/x/y.git",
            ),
        ]
    )
    with pytest.raises(UpdateError) as excinfo:
        asyncio.run(updater.pull())
    message = str(excinfo.value)
    assert "ghp_secret" not in message
    assert "git pull failed" in message
