"""The unattended watcher: check Capillary's online docs, and when something changed, prepare an update for a person to review.

    python -m app.sync watch      what a schedule runs (once a day): see below
    python -m app.sync review     print the pending update: summary and changed files
    python -m app.sync adopt      merge the reviewed update into your branch (fast-forward only) and clean up
    python -m app.sync discard    throw the pending update away

`watch` never touches your working tree and never merges or pushes. It
  1. makes a git worktree on a new branch `docs-update/<time>` (a copy of the last commit, outside the repository),
  2. fetches the docs there and applies value-only changes by code (`app.sync update --no-text`),
  3. if pages remain whose steps or wording changed, starts a Claude session (the `claude` command, your own sign-in,
     no API key) with `knowledge_base/UPDATE_RUNBOOK.md` and a restricted set of tools,
  4. runs the checks itself (tests, template lint, audit, key facts), whatever Claude says,
  5. commits the result on that branch, writes a summary, and sends a notification.
A person then reads the branch and runs `adopt`. Until then nothing live has changed, and the kits keep their warning.
"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.sync.gate import GateResult, passed, run_gate

HOME_ENV = "DOCS_WATCH_HOME"
CLAUDE_TIMEOUT = 45 * 60
RUNBOOK = "knowledge_base/UPDATE_RUNBOOK.md"

# What the unattended session may do: read and edit files, look at the docs site, run the project's own checks.
# Nothing that commits, merges, pushes or switches branches.
ALLOWED_TOOLS = [
    "Read",
    "Edit",
    "Write",
    "Glob",
    "Grep",
    "WebFetch(domain:docs.capillarytech.com)",
    "Bash(uv run python -m app.sync *)",
    "Bash(uv run pytest*)",
    "Bash(uv run python -m app.kb.lint*)",
    "Bash(uv run python -m evals.audit_kb*)",
    "Bash(diff *)",
    "Bash(git diff*)",
    "Bash(git status*)",
    "Bash(git log*)",
]
DENIED_TOOLS = ["Bash(git push*)", "Bash(git commit*)", "Bash(git merge*)", "Bash(git checkout*)", "Bash(git branch*)", "Bash(git reset*)", "Bash(git worktree*)", "Bash(rm *)"]


class WatchError(Exception):
    """The watcher can't continue (not a git repository, a git command failed)."""


@dataclass
class UpdateOutcome:
    status: str  # nothing | fetch-failed | merged | ready | needs-person
    detail: str = ""


@dataclass
class WatchResult:
    status: str  # no-change | fetch-failed | waiting | running | ready | partial | needs-you | error
    detail: str = ""
    branch: str | None = None
    worktree: str | None = None
    flagged: list[str] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    summary: str | None = None
    created_at: str = ""


Updater = Callable[[Path], UpdateOutcome]  # runs the value update in the worktree
Flagged = Callable[[Path], list[str]]  # pages still marked "changed since review" in the worktree
Claude = Callable[[Path, str], str]  # (worktree, prompt) -> Claude's final reply
Notifier = Callable[[str, str, str | None], None]  # (title, message, path of the review summary or None)


def watch_home() -> Path:
    return Path(os.environ.get(HOME_ENV) or Path.home() / ".hydra-docs-watch")


def _git(root: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise WatchError(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


# ── the real helpers (replaced in tests) ───────────────────────────────────────────────────────────


def run_update(worktree: Path) -> UpdateOutcome:
    """Fetch the docs and apply value-only changes, with the worktree's own code and knowledge base."""
    done = subprocess.run(["uv", "run", "python", "-m", "app.sync", "update", "--no-text"], cwd=worktree, capture_output=True, text=True, check=False)
    first = (done.stdout.strip().splitlines() or [""])[0]
    status, _, detail = first.partition(":")
    if status not in ("nothing", "fetch-failed", "merged", "ready", "needs-person"):
        return UpdateOutcome("fetch-failed", f"the update command failed: {(done.stderr or done.stdout).strip()[-300:]}")
    return UpdateOutcome(status, detail.strip())


def flagged_pages(worktree: Path) -> list[str]:
    done = subprocess.run(["uv", "run", "python", "-m", "app.sync", "status", "--json"], cwd=worktree, capture_output=True, text=True, check=False)
    try:
        return [c["slug"] for c in json.loads(done.stdout)["changed"]]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise WatchError(f"couldn't read the sync status: {(done.stderr or done.stdout).strip()[-300:]}") from None


def claude_session(worktree: Path, prompt: str) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise WatchError("the `claude` command is not installed")
    cmd = [exe, "-p", "--output-format", "text", "--no-session-persistence", "--permission-mode", "acceptEdits"]
    cmd += ["--allowedTools", *ALLOWED_TOOLS, "--disallowedTools", *DENIED_TOOLS]
    done = subprocess.run(cmd, cwd=worktree, input=prompt, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT, check=False)
    if done.returncode:
        raise WatchError(f"claude exited with {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip()


_NOTIFY = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
# A dialog stays on screen until someone answers it, so it works when banners are switched off. "Open summary" opens the review file.
_DIALOG = """on run argv
  set r to display dialog (item 2 of argv) with title (item 1 of argv) buttons {"Later", "Open summary"} default button "Open summary" giving up after 86400
  if button returned of r is "Open summary" then do shell script "open " & quoted form of (item 3 of argv)
end run"""


def mac_notification(title: str, message: str, summary: str | None = None) -> None:
    """Tell a person on macOS: a notification (quiet, may be hidden by settings) and, when there is a summary to read, a dialog
    that waits for an answer. Text is passed as arguments, never built into the script. Does nothing on other systems."""
    subprocess.run(["osascript", "-e", _NOTIFY, title, message], capture_output=True, check=False)
    if summary:
        # not waited for: the watcher finishes while the dialog stays up
        subprocess.Popen(["osascript", "-e", _DIALOG, title, message, summary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# ── the run ────────────────────────────────────────────────────────────────────────────────────────


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True


def prompt_for(pages: list[str], summary_hint: str = "") -> str:
    listing = "\n".join(f"- {p}" for p in pages)
    return (
        f"Capillary's online SDK docs changed. Read {RUNBOOK} and follow it exactly.\n\n"
        f"Pages whose steps or wording changed and that still need handling:\n{listing}\n\n"
        "Make the guides say what the pages now say, update the step texts and FAQ built from them, accept only the pages you fully "
        "handled, and get every check green. Do not commit or merge. Your final reply is the review summary in the format the "
        f"runbook describes.{summary_hint}"
    )


def watch(
    repo_root: Path,
    *,
    home: Path | None = None,
    updater: Updater = run_update,
    flagged: Flagged = flagged_pages,
    claude: Claude = claude_session,
    gate_fn: Callable[[Path], list[GateResult]] = run_gate,
    notify: Notifier = mac_notification,
    now: datetime | None = None,
) -> WatchResult:
    if not (repo_root / ".git").exists():
        raise WatchError("not a git repository")
    home = home or watch_home()
    (home / "runs").mkdir(parents=True, exist_ok=True)
    lock, pending_file = home / "lock", home / "pending.json"
    if lock.is_file() and _alive(int(lock.read_text().strip() or 0)):
        return WatchResult("running", "another watch is still running")
    if pending_file.is_file():
        pending = json.loads(pending_file.read_text())
        return WatchResult("waiting", f"an update is waiting for review on {pending['branch']}", branch=pending["branch"], worktree=pending["worktree"])
    lock.write_text(str(os.getpid()))
    try:
        return _run(repo_root, home, updater, flagged, claude, gate_fn, notify, now)
    finally:
        lock.unlink(missing_ok=True)


def _run(repo_root, home, updater, flagged, claude, gate_fn, notify, now) -> WatchResult:
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
    base = _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if base == "HEAD":
        raise WatchError("the repository is not on a branch")
    branch, worktree = f"docs-update/{stamp}", home / "worktrees" / stamp
    _git(repo_root, "worktree", "add", "-q", "-b", branch, str(worktree), "HEAD")
    if (repo_root / ".env").is_file():
        (worktree / ".env").symlink_to(repo_root / ".env")  # the checks need the same settings; the secret stays where it is
    result = WatchResult("error", branch=branch, worktree=str(worktree), created_at=stamp)

    def drop(status: str, detail: str) -> WatchResult:
        _git(repo_root, "worktree", "remove", "--force", str(worktree), check=False)
        _git(repo_root, "branch", "-q", "-D", branch, check=False)
        result.status, result.detail, result.branch, result.worktree = status, detail, None, None
        return result

    try:
        outcome = updater(worktree)
        if outcome.status == "nothing":
            return drop("no-change", "the online docs match what was last reviewed")
        if outcome.status == "fetch-failed":
            notify("Docs watch", "Couldn't read Capillary's docs this time; it will try again.", None)
            return drop("fetch-failed", outcome.detail)

        pages = flagged(worktree)
        session_note, session_failed = "", False
        if pages:
            try:
                session_note = claude(worktree, prompt_for(pages))
            except Exception as error:  # noqa: BLE001  # a failed session still leaves the branch for a person
                session_note, session_failed = f"The Claude session did not finish: {error}", True
        checks = gate_fn(worktree)
        result.checks = [asdict(c) for c in checks]
        result.flagged = flagged(worktree)
        _git(worktree, "add", "-A")
        if _git(worktree, "status", "--porcelain").strip():
            _git(worktree, "commit", "-q", "-m", f"Docs update for review ({', '.join(pages) or 'values only'})")
        result.status = "needs-you" if not passed(checks) or session_failed else ("partial" if result.flagged else "ready")
        result.detail = session_note
        result.summary = str(_write_summary(home, worktree, base, result, stamp))
        (home / "pending.json").write_text(json.dumps({**asdict(result), "base": base}, indent=1) + "\n")
        notify(*_message(result), result.summary)
        return result
    except Exception:
        _git(repo_root, "worktree", "remove", "--force", str(worktree), check=False)
        _git(repo_root, "branch", "-q", "-D", branch, check=False)
        raise


def _message(result: WatchResult) -> tuple[str, str]:
    if result.status == "ready":
        return "Docs update ready for review", f"All checks passed. Review branch {result.branch}, then run: python -m app.sync adopt"
    if result.status == "partial":
        return "Docs update ready, some pages left", f"Checks passed; {len(result.flagged)} page(s) still need you: {', '.join(result.flagged[:4])}"
    failing = [c["name"] for c in result.checks if not c["ok"]]
    return "Docs update needs you", f"Failed: {', '.join(failing) or 'the Claude session'}. Branch {result.branch} has what was done so far."


def _write_summary(home: Path, worktree: Path, base: str, result: WatchResult, stamp: str) -> Path:
    stat = _git(worktree, "diff", "--stat", f"{base}..HEAD", check=False).strip()
    lines = [
        f"# Docs update {stamp}: {result.status}",
        "",
        f"Branch `{result.branch}` (worktree `{result.worktree}`), based on `{base}`.",
        "",
        "## Checks",
        *[f"- {'ok' if c['ok'] else 'FAILED'}: {c['name']}" + (f" ({c['detail'].splitlines()[-1]})" if not c["ok"] and c["detail"] else "") for c in result.checks],
        "",
        "## Pages still flagged for a person",
        *([f"- {s}" for s in result.flagged] or ["- none"]),
        "",
        "## What Claude reported",
        result.detail or "(nothing: only value updates were needed)",
        "",
        "## Changed files",
        "```",
        stat or "no file changed",
        "```",
        "",
        "Read the diff: `git diff " + f"{base}...{result.branch}`. Merge with `python -m app.sync adopt`, or throw it away with `python -m app.sync discard`.",
    ]
    path = home / "runs" / f"{stamp}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ── after the run: look, merge, discard ────────────────────────────────────────────────────────────


def _pending(home: Path) -> dict | None:
    path = home / "pending.json"
    return json.loads(path.read_text()) if path.is_file() else None


def review(home: Path | None = None) -> str:
    pending = _pending(home or watch_home())
    if not pending:
        return "nothing is waiting for review"
    return Path(pending["summary"]).read_text(encoding="utf-8") if pending.get("summary") else json.dumps(pending, indent=1)


def _clear(repo_root: Path, home: Path, pending: dict) -> None:
    _git(repo_root, "worktree", "remove", "--force", pending["worktree"], check=False)
    _git(repo_root, "branch", "-q", "-D", pending["branch"], check=False)
    (home / "pending.json").unlink(missing_ok=True)


def adopt(repo_root: Path, home: Path | None = None, force: bool = False) -> str:
    """Merge the reviewed update into the branch it started from. Fast-forward only: it never rewrites history."""
    home = home or watch_home()
    pending = _pending(home)
    if not pending:
        raise WatchError("nothing is waiting for review")
    if pending["status"] == "needs-you" and not force:
        raise WatchError("the checks did not pass; fix the branch first, or use --force if you have read it and accept it")
    if _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD").strip() != pending["base"]:
        raise WatchError(f"switch to `{pending['base']}` first")
    if _git(repo_root, "status", "--porcelain", "--untracked-files=no").strip():
        raise WatchError("you have uncommitted changes; commit or stash them first")
    done = subprocess.run(["git", "merge", "--ff-only", pending["branch"]], cwd=repo_root, capture_output=True, text=True, check=False)
    if done.returncode:
        raise WatchError(f"`{pending['base']}` has moved since the update was prepared, so it can't fast-forward; merge it yourself or discard it and run watch again")
    _clear(repo_root, home, pending)
    return f"merged {pending['branch']} into {pending['base']} (not pushed)"


def discard(repo_root: Path, home: Path | None = None) -> str:
    home = home or watch_home()
    pending = _pending(home)
    if not pending:
        return "nothing is waiting for review"
    _clear(repo_root, home, pending)
    return f"discarded {pending['branch']}"


# ── the schedule (macOS launchd) ───────────────────────────────────────────────────────────────────

LABEL = "com.hydra.docs-watch"


def plist(repo_root: Path, hour: int = 9, minute: int = 0) -> str:
    """A launchd job that runs `watch` every day. launchd also runs a missed run when the Mac wakes up."""
    uv = shutil.which("uv") or "/opt/homebrew/bin/uv"
    path = ":".join(dict.fromkeys([str(Path(uv).parent), str(Path(shutil.which("claude") or "/opt/homebrew/bin/claude").parent), "/usr/local/bin", "/usr/bin", "/bin"]))
    log = watch_home() / "watch.log"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{uv}</string><string>run</string><string>python</string><string>-m</string><string>app.sync</string><string>watch</string></array>
  <key>WorkingDirectory</key><string>{repo_root}</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer></dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
"""


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
