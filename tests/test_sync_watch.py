"""The unattended watcher: detect, prepare an update on a branch, check it, notify, and wait for a person."""

import os
from pathlib import Path

import pytest
from test_sync_update import (  # the same fixtures as the update tests: a real git repository and a fake docs site
    PAGES,
    Site,
    all_bumped,
    baseline,
    git,
    make_repo,
    ok_gate,
    prose_change,
)

from app.sync.gate import GateResult
from app.sync.impact import store_for
from app.sync.models import load_config
from app.sync.propose import propose
from app.sync.status import sync_status
from app.sync.watch import (
    ALLOWED_TOOLS,
    DENIED_TOOLS,
    UpdateOutcome,
    WatchError,
    adopt,
    discard,
    plist,
    prompt_for,
    review,
    watch,
)


@pytest.fixture
def world(tmp_path):
    repo, kb = make_repo(tmp_path)
    site = Site(PAGES)
    baseline(kb, site)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.test")
    git(repo, "config", "user.name", "Test")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "baseline")
    notes: list[tuple[str, str]] = []
    claude_calls: list[tuple[Path, str]] = []

    def updater(worktree: Path) -> UpdateOutcome:
        result = propose(worktree, worktree / "kb", merge=True, gate_fn=ok_gate, fetcher=site)
        return UpdateOutcome(result.status, result.detail)

    def flagged(worktree: Path) -> list[str]:
        return [c["slug"] for c in sync_status(worktree / "kb")["changed"]]

    class W:
        pass

    w = W()
    w.repo, w.kb, w.site, w.home, w.notes, w.claude_calls = repo, kb, site, tmp_path / "home", notes, claude_calls
    w.updater, w.flagged = updater, flagged
    w.run = lambda claude=None, gate=ok_gate, **kw: watch(
        repo, home=w.home, updater=kw.get("updater", updater), flagged=flagged, claude=claude or (lambda wt, p: ""), gate_fn=gate, notify=lambda t, m, p=None: notes.append((t, m))
    )
    return w


def fix_web_guide(worktree: Path, prompt: str) -> str:
    """A stand-in for the Claude session: edits the guide and accepts the page, like the runbook says."""
    guide = worktree / "kb" / "web" / "direct.md"
    guide.write_text(guide.read_text().replace("Web 1.0.0", "Web 2.0.0\nRun `hydra init` first."), encoding="utf-8")
    store = store_for(load_config(worktree / "kb"), worktree / "kb")
    manifest = store.load()
    store.accept(manifest, ["web-start"])
    store.save(manifest)
    return "**Changed:** web-start: web/direct.md\n**Checks:** green"


def test_nothing_changed_leaves_no_trace(world):
    result = world.run()
    assert result.status == "no-change" and result.branch is None
    assert "docs-update" not in git(world.repo, "branch") and "worktrees" not in git(world.repo, "worktree", "list")
    assert not (world.home / "pending.json").exists() and world.notes == []


def test_a_value_only_change_is_prepared_without_claude_and_waits_for_review(world):
    all_bumped(world.site)
    result = world.run(claude=lambda wt, p: pytest.fail("Claude is not needed for a value-only change"))
    assert result.status == "ready" and result.flagged == [] and result.branch.startswith("docs-update/")
    assert "sdk_version: 1.0.0" in (world.kb / "android" / "direct.md").read_text()  # your branch is untouched
    assert "sdk_version: 2.0.0" in git(world.repo, "show", f"{result.branch}:kb/android/direct.md")
    assert git(world.repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main" and not git(world.repo, "status", "--porcelain").strip()
    assert (world.home / "pending.json").is_file() and Path(result.summary).is_file()
    assert world.notes[-1][0] == "Docs update ready for review"
    assert "adopt" in review(world.home) and "ready" in review(world.home)


def test_changed_steps_go_to_a_claude_session_with_the_runbook_and_the_pages(world):
    prose_change(world.site)
    result = world.run(claude=lambda wt, p: world.claude_calls.append((wt, p)) or fix_web_guide(wt, p))
    assert result.status == "ready" and result.flagged == []
    (worktree, prompt), = world.claude_calls
    assert worktree == Path(result.worktree) and "UPDATE_RUNBOOK.md" in prompt and "- web-start" in prompt
    assert "Run `hydra init` first." in git(world.repo, "show", f"{result.branch}:kb/web/direct.md")
    assert "Web 1.0.0" in (world.kb / "web" / "direct.md").read_text()  # not live until a person adopts it
    assert "**Changed:** web-start" in review(world.home)


def test_a_page_claude_leaves_makes_it_partial(world):
    prose_change(world.site)
    result = world.run(claude=lambda wt, p: "I left web-start: it contradicts the internal runbook.")
    assert result.status == "partial" and result.flagged == ["web-start"]
    assert "web-start" in world.notes[-1][1]


def test_failed_checks_or_a_failed_session_means_it_needs_you(world):
    all_bumped(world.site)
    bad = lambda root: [GateResult("tests", False, "1 failed\nFAILED test_x")]
    result = world.run(gate=bad)
    assert result.status == "needs-you" and "tests" in world.notes[-1][1] and "FAILED" in review(world.home)
    with pytest.raises(WatchError, match="did not pass"):
        adopt(world.repo, world.home)
    assert "docs-update" in git(world.repo, "branch")  # kept for a person
    discard(world.repo, world.home)

    prose_change(world.site)

    def crash(wt, p):
        raise RuntimeError("not signed in")

    result = world.run(claude=crash)
    assert result.status == "needs-you" and "not signed in" in review(world.home)


def test_it_waits_while_an_update_is_unreviewed_and_while_another_run_is_active(world):
    all_bumped(world.site)
    first = world.run()
    again = world.run(updater=lambda wt: pytest.fail("must not start a second update"))
    assert again.status == "waiting" and again.branch == first.branch
    assert git(world.repo, "branch").count("docs-update/") == 1
    discard(world.repo, world.home)
    (world.home / "lock").write_text(str(os.getpid()))  # this very process stands in for a running watch
    assert world.run().status == "running"
    (world.home / "lock").unlink()


def test_an_unreadable_site_leaves_nothing_behind(world):
    world.site.down = True
    result = world.run()
    assert result.status == "fetch-failed" and "docs-update" not in git(world.repo, "branch")
    assert not (world.home / "pending.json").exists() and not (world.home / "lock").exists()
    assert world.notes and "try again" in world.notes[-1][1]


def test_adopting_merges_fast_forward_only_and_cleans_up(world):
    all_bumped(world.site)
    result = world.run()
    # your branch has to be the one it started from, and clean
    git(world.repo, "checkout", "-q", "-b", "elsewhere")
    with pytest.raises(WatchError, match="switch to `main`"):
        adopt(world.repo, world.home)
    git(world.repo, "checkout", "-q", "main")
    (world.kb / "faq.yaml").write_text("edited by a person", encoding="utf-8")
    with pytest.raises(WatchError, match="uncommitted"):
        adopt(world.repo, world.home)
    git(world.repo, "checkout", "--", "kb/faq.yaml")

    message = adopt(world.repo, world.home)
    assert result.branch in message and "not pushed" in message
    assert "sdk_version: 2.0.0" in (world.kb / "android" / "direct.md").read_text()
    assert "docs-update" not in git(world.repo, "branch") and not (world.home / "pending.json").exists()
    assert not Path(result.worktree).exists() and "origin" not in git(world.repo, "remote")


def test_adopting_refuses_when_your_branch_moved_on(world):
    all_bumped(world.site)
    world.run()
    (world.repo / "NOTES.md").write_text("a new commit on main", encoding="utf-8")
    git(world.repo, "add", "-A")
    git(world.repo, "commit", "-q", "-m", "someone committed")
    with pytest.raises(WatchError, match="moved"):
        adopt(world.repo, world.home)
    assert "docs-update" in git(world.repo, "branch")  # nothing is lost
    assert "discarded" in discard(world.repo, world.home)
    assert discard(world.repo, world.home) == "nothing is waiting for review"


def test_the_session_is_restricted_and_the_schedule_is_daily(tmp_path):
    assert not any(t.startswith("Bash(git push") for t in ALLOWED_TOOLS) and "Bash(git push*)" in DENIED_TOOLS
    assert all("commit" not in t and "merge" not in t for t in ALLOWED_TOOLS) and {"Bash(git commit*)", "Bash(git merge*)"} <= set(DENIED_TOOLS)
    text = prompt_for(["a", "b"])
    assert "- a" in text and "- b" in text and "Do not commit or merge" in text
    job = plist(tmp_path, hour=7, minute=30)
    assert "app.sync" in job and "<string>watch</string>" in job and f"<string>{tmp_path}</string>" in job
    assert "<integer>7</integer>" in job and "<integer>30</integer>" in job and "com.hydra.docs-watch" in job


def test_a_person_is_told_by_notification_and_by_a_dialog_that_stays_up(monkeypatch):
    from app.sync import watch as w

    ran, started = [], []
    monkeypatch.setattr(w.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    monkeypatch.setattr(w.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
    w.mac_notification("Title", "It's ready", None)
    assert len(ran) == 1 and started == []  # no summary, so just the quiet notification
    w.mac_notification("Title", "It's ready", "/runs/x.md")
    cmd, kw = started[0]
    assert cmd[-3:] == ["Title", "It's ready", "/runs/x.md"] and kw["start_new_session"] and "Open summary" in cmd[2]
    assert "It's ready" not in cmd[2]  # the text travels as an argument, never inside the script
