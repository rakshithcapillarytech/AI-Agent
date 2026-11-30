"""Automatic text updates: when the steps or wording on an online page change, a model proposes exact edits to our guides.

The model is never trusted. It returns edits as (file, exact old text, new text, a quote from the online page). Each edit
is checked by code before it is written:
  - the file is one this page feeds (its guides, its platform's step texts, the FAQ);
  - the old text occurs exactly once in that file;
  - the quote appears word for word on the current online page;
  - every version, number, URL and code name in the new text is on the online page or was already in the file
    (so nothing is invented);
  - the edit is small (the guides are rewritten in places, never wholesale).
If one edit of a page fails, the whole page is left for a person. The result then goes through the same tests and key-fact
checks as a value update, and is recorded in `auto-applied.json` so clients' guides say it was updated automatically.
"""

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path

from app.sync.diff import page_diff
from app.sync.models import SyncConfig
from app.sync.store import SnapshotStore

MAX_PAGE_CHARS = 14_000
MAX_FILE_CHARS = 150_000
MAX_OLD_CHARS = 1_500
MAX_NEW_CHARS = 2_500
AUTO_APPLIED = "auto-applied.json"
RETRIES = 2  # times the model may correct a rejected answer

Asker = Callable[[str], str]  # prompt -> the model's reply text

def model_asker(models: list, attempts: int = 3, pause: float = 12.0, sleep: Callable[[float], None] = time.sleep) -> Asker:
    """An Asker that tries each model in turn, waiting and retrying a busy one (free-tier models answer 503 "high demand"
    in bursts). Raises the last error when none answers, which leaves the page for a person."""

    def ask(prompt: str) -> str:
        from app.graph.messages import message_text

        last: Exception | None = None
        for model in models:
            for attempt in range(attempts):
                try:
                    return message_text(model.invoke(prompt).content)
                except Exception as error:  # noqa: BLE001
                    last = error
                    if attempt + 1 < attempts:
                        sleep(pause * (attempt + 1))
        raise last or RuntimeError("no model configured")

    return ask


def claude_cli_asker(model: str | None = None, timeout: int = 900) -> Asker:
    """Ask Claude through the `claude` command line tool (Claude Code, `claude -p`) with every tool switched off: it only
    answers. It uses the sign-in of whoever runs it, so no API key has to be kept on the machine."""
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("the `claude` command is not installed")

    def ask(prompt: str) -> str:
        cmd = [exe, "-p", "--output-format", "text", "--no-session-persistence", "--tools", ""]
        if model:
            cmd += ["--model", model]
        done = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, check=False)
        if done.returncode or not done.stdout.strip():
            raise RuntimeError(f"claude exited with {done.returncode}: {(done.stderr or done.stdout).strip()[:200]}")
        return done.stdout

    return ask


def as_model(ask: Asker):
    """Lets code written for a chat model (`invoke(prompt).content`) use an Asker."""
    from types import SimpleNamespace

    return SimpleNamespace(invoke=lambda prompt: SimpleNamespace(content=ask(prompt)))


def claude_api_asker(model: str) -> Asker:
    from langchain_anthropic import ChatAnthropic

    chat = ChatAnthropic(model=model, max_tokens=16_000, streaming=True)
    return model_asker([chat], attempts=3, pause=10.0)


def default_asker() -> Asker:
    """The model that rewrites guides is always Claude, never the Gemini model that powers the portal's chat:
    the Anthropic API when ANTHROPIC_API_KEY is set, else the `claude` command line tool. Raises when neither exists
    (the update then still applies values and leaves changed steps for a person)."""
    model = os.environ.get("DOCS_SYNC_MODEL") or None
    if os.environ.get("ANTHROPIC_API_KEY"):
        return claude_api_asker(model or "claude-sonnet-5-5")
    return claude_cli_asker(model)


PROMPT = """You maintain integration guides for Capillary's Hydra SDK. An official docs page changed after our guides \
were last reviewed. Update OUR files so they say what the page now says.

Page: {title} ({slug})
{body}

Files you may edit (each is shown in full below):
{files}

Rules:
- Use only facts that are on the page. Copy names, versions, values and URLs exactly. Never invent anything.
- Change as little as possible: replace only the sentences, steps or lines that are now wrong, add what is new.
- "old" must be copied exactly from a file and occur only once in it; make it long enough to be unique.
- "evidence" must be a short sentence copied word for word from the CURRENT page that supports the new text.
- Keep Markdown and YAML valid. In step_summaries and faq files, keep the "evidence" entries true: they must be exact \
text that still appears in the guide after your edits, so update them together with the guide.
- If the change does not affect any file, return no edits and set "no_impact" to true.
- If you cannot tell what to change, or the page contradicts our guide in a way a person should decide, return no edits \
and put the reason in "needs_person".

Reply with only JSON:
{{"edits": [{{"file": "<path as listed>", "old": "...", "new": "...", "evidence": "..."}}], "no_impact": false, "needs_person": ""}}

{contents}"""


@dataclass
class TextEdit:
    file: str
    old: str
    new: str
    evidence: str


@dataclass
class PageRewrite:
    slug: str
    edits: list[TextEdit] = field(default_factory=list)
    no_impact: bool = False
    problem: str = ""  # set when a person has to handle this page

    @property
    def ok(self) -> bool:
        return not self.problem


@dataclass
class RewritePlan:
    pages: list[PageRewrite] = field(default_factory=list)

    @property
    def accepted(self) -> list[PageRewrite]:
        return [p for p in self.pages if p.ok]

    @property
    def needs_person(self) -> dict[str, str]:
        return {p.slug: p.problem for p in self.pages if not p.ok}


_WORDS = re.compile(r"\s+")
# things a model could invent: anything with a digit, a URL, a dotted or camel-case name, a backticked or quoted code name
_HARD = re.compile(r"https?://[^\s)>\"'`]+|`[^`\n]+`|[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+|[\w.\-+/:@]*\d[\w.\-+/:@]*|\b[a-z]+[A-Z]\w*\b|\b[A-Z][a-z0-9]+[A-Z]\w*\b")


def _flat(text: str) -> str:
    return _WORDS.sub(" ", text).strip()


def _hard_tokens(text: str) -> set[str]:
    return {t.strip("`.,;:()") for t in _HARD.findall(text) if len(t.strip("`.,;:()")) > 1}


def _fence(text: str) -> str:
    match = re.search(r"\{.*\}", re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE), re.DOTALL)
    return match.group(0) if match else ""


def parse_reply(reply: str) -> tuple[list[TextEdit], bool, str]:
    """(edits, no_impact, needs_person) from the model's reply; raises ValueError when it isn't the agreed JSON."""
    try:
        data = json.loads(_fence(reply))
        edits = [TextEdit(str(e["file"]), str(e["old"]), str(e["new"]), str(e.get("evidence", ""))) for e in data.get("edits") or []]
        return edits, bool(data.get("no_impact")), str(data.get("needs_person") or "")
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("the model's answer was not the expected JSON") from error


def check_edits(edits: list[TextEdit], files: dict[str, str], page_text: str, max_edits: int) -> str:
    """'' when every edit is acceptable, else the reason a person has to look. `files` are the editable files' texts."""
    if len(edits) > max_edits:
        return f"too many edits ({len(edits)}) for one page to apply by itself"
    page_flat, page_tokens = _flat(page_text), _hard_tokens(page_text)
    working = dict(files)
    for e in edits:
        if e.file not in files:
            return f"an edit named a file this page doesn't feed: {e.file}"
        if not e.old.strip() or e.old == e.new:
            return f"an empty or unchanged edit in {e.file}"
        if len(e.old) > MAX_OLD_CHARS or len(e.new) > MAX_NEW_CHARS:
            return f"an edit in {e.file} is too large to apply by itself"
        if working[e.file].count(e.old) != 1:
            return f"the text to replace in {e.file} is not found exactly once"
        if not e.evidence.strip() or _flat(e.evidence) not in page_flat:
            return f"an edit in {e.file} quotes something that is not on the online page"
        invented = sorted(t for t in _hard_tokens(e.new) - _hard_tokens(e.old) if t not in page_tokens and t not in working[e.file])
        if invented:
            return f"an edit in {e.file} contains values that are not on the online page: {', '.join(invented[:4])}"
        working[e.file] = working[e.file].replace(e.old, e.new, 1)
    return ""


def editable_files(config: SyncConfig, kb_dir: Path, slug: str) -> list[str]:
    """Files (relative to the knowledge base) a change on this page may touch: its guides, those platforms' step texts, the FAQ."""
    guides = config.guides_for_page(slug)
    platforms = sorted({g.split("/")[0] for g in guides if not g.startswith("_shared/")})
    names = list(guides) + [f"step_summaries/{p}.yaml" for p in platforms] + ["faq.yaml"]
    return [n for n in dict.fromkeys(names) if (kb_dir / n).is_file()]


_UPDATED = re.compile(r"^updatedAt:.*$", re.MULTILINE)
MAX_TRIVIAL_WORDS = 3


def trivial_change(old: str | None, new: str | None) -> bool:
    """True for a change a model may call irrelevant: a few words (a typo, a rewording) and nothing with a digit, a code
    name or a link. A flipped default or a new step is far more than that, whatever the model says about it."""
    if old is None or new is None:
        return False
    a, b = _UPDATED.sub("", old).split(), _UPDATED.sub("", new).split()
    changed: list[str] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            changed += a[i1:i2] + b[j1:j2]
    return len(changed) <= 2 * MAX_TRIVIAL_WORDS and not any(re.search(r"[\d`/:_.]|[a-z][A-Z]", w.strip(".,;:!?()\"'")) for w in changed)


def _body(store: SnapshotStore, slug: str) -> str:
    diff = page_diff(store, slug, context=3, max_lines=300)
    page = (store.read_page(slug) or "")[:MAX_PAGE_CHARS]
    parts = []
    if diff:
        parts.append("What changed (unified diff, reviewed -> current):\n" + "\n".join(diff))
    parts.append("Current page text:\n" + page)
    return "\n\n".join(parts)


def rewrite_page(config: SyncConfig, kb_dir: Path, store: SnapshotStore, slug: str, title: str, ask: Asker, max_edits: int) -> PageRewrite:
    result = PageRewrite(slug)
    names = editable_files(config, kb_dir, slug)
    if not names:
        result.problem = "no guide is built from this page"
        return result
    files = {n: (kb_dir / n).read_text(encoding="utf-8") for n in names}
    contents = "\n\n".join(f"=== FILE: {n} ===\n{text[:MAX_FILE_CHARS]}\n=== END FILE ===" for n, text in files.items())
    prompt = PROMPT.format(title=title or slug, slug=slug, body=_body(store, slug), files="\n".join(f"- {n}" for n in names), contents=contents)
    feedback = ""
    for attempt in range(1 + RETRIES):
        try:
            edits, no_impact, needs_person = parse_reply(ask(prompt + feedback))
            problem = ""
            if needs_person:
                result.problem = f"the model asked for a person: {needs_person[:200]}"
                return result
            if edits:
                problem = check_edits(edits, files, store.read_page(slug) or "", max_edits)
            elif not no_impact:
                problem = "the model proposed no edits and did not say the change is irrelevant"
            elif not trivial_change(store.read_reviewed(slug), store.read_page(slug)):
                problem = "the model called the change irrelevant, but it changes more than a few plain words"
        except ValueError as error:
            problem = str(error)
        except Exception as error:  # noqa: BLE001  # a model outage must leave the page flagged, not stop the run
            result.problem = f"the model could not be reached ({type(error).__name__})"
            return result
        if not problem:
            result.edits, result.no_impact, result.problem = edits, no_impact and not edits, ""
            return result
        # tell the model what was wrong and let it try again: most failures are a paraphrased "old" text
        feedback = (
            f"\n\nYour previous answer was rejected: {problem}. Reply again with corrected JSON. Copy every "
            '"old" exactly from the file as shown, and every "evidence" exactly from the current page.'
        )
        result.problem = problem
    return result


def plan_rewrites(config: SyncConfig, kb_dir: Path, store: SnapshotStore, slugs: list[str], ask: Asker) -> RewritePlan:
    manifest = store.load()
    plan = RewritePlan()
    limit = config.auto_update.max_text_edits_per_page
    for slug in slugs:
        record = manifest.pages.get(slug)
        if record is None or record.removed:
            plan.pages.append(PageRewrite(slug, problem="the page was removed from the online docs"))
        else:
            plan.pages.append(rewrite_page(config, kb_dir, store, slug, record.title, ask, limit))
    # two pages must not both edit the same text: the second would be applied to something already changed
    seen: dict[tuple[str, str], str] = {}
    for page in plan.pages:
        if not page.ok:
            continue
        for e in page.edits:
            if (other := seen.setdefault((e.file, e.old), page.slug)) != page.slug:
                page.problem = f"conflicts with the change from {other}"
                break
    return plan


def apply_rewrites(kb_dir: Path, plan: RewritePlan) -> list[str]:
    """Write the accepted edits. Returns the files (relative to the knowledge base) that changed."""
    changed: dict[str, str] = {}
    for page in plan.accepted:
        for e in page.edits:
            path = kb_dir / e.file
            text = changed.get(e.file) or path.read_text(encoding="utf-8")
            if text.count(e.old) != 1:  # an earlier edit changed it: skip rather than guess
                continue
            changed[e.file] = text.replace(e.old, e.new, 1)
    for name, text in changed.items():
        (kb_dir / name).write_text(text, encoding="utf-8")
    return sorted(changed)


def record_applied(store: SnapshotStore, plan: RewritePlan, now: datetime | None = None) -> None:
    """Remember what was changed without a person, so kits can say so until someone confirms it."""
    log = store.read_json(AUTO_APPLIED) or {"entries": []}
    stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    for page in plan.accepted:
        log["entries"].append(
            {
                "slug": page.slug,
                "applied_at": stamp,
                "confirmed": False,
                "no_impact": page.no_impact,
                "files": sorted({e.file for e in page.edits}),
                "edits": [{"file": e.file, "old": e.old, "new": e.new, "evidence": e.evidence} for e in page.edits],
            }
        )
    store.write_json(AUTO_APPLIED, log)


def unconfirmed(store: SnapshotStore) -> list[dict]:
    return [e for e in (store.read_json(AUTO_APPLIED) or {}).get("entries", []) if not e.get("confirmed")]


def confirm_applied(store: SnapshotStore) -> int:
    """A person has read the automatic text updates: the notice in clients' guides goes away. Returns how many."""
    log = store.read_json(AUTO_APPLIED) or {"entries": []}
    pending = [e for e in log["entries"] if not e.get("confirmed")]
    for e in pending:
        e["confirmed"] = True
    store.write_json(AUTO_APPLIED, log)
    return len(pending)
