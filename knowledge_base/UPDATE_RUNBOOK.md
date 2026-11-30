# Runbook: update the guides after Capillary's online docs changed

You are an unattended Claude session started by `python -m app.sync watch`. You work in a git worktree on a branch of
its own. A person reads your branch before anything reaches clients. You cannot ask questions, so when something is
unclear, leave it flagged and say why. Never invent anything.

## What is already done when you start
- The online pages were fetched into `knowledge_base/source/capillary-docs/` (the snapshot).
- Pages whose only change was a version-like value were already updated everywhere by code.
- The pages you were given in the prompt are the ones that changed in other ways (steps, wording, names, new or removed
  content). They are still marked as "changed since review". Handling them is your job.

## For each page you were given
1. See what changed: `uv run python -m app.sync report` lists each page with the guides, FAQ answers and step texts that rest
   on it. The old reviewed copy is in `knowledge_base/source/capillary-docs/reviewed/<slug>.md`, the new one in `pages/<slug>.md`.
   Compare the two with `diff` or by reading them. You may also read the live page (WebFetch on docs.capillarytech.com).
2. Find what in OUR files is now wrong or missing. The guides are `knowledge_base/<platform>/direct.md` and `firebase.md` and
   `knowledge_base/_shared/*.md`; `knowledge_base/sources.yaml` says which pages feed which guide.
3. Edit those files with the smallest change that makes them say what the page now says:
   - Copy names, versions, values, URLs and code exactly from the page. Never invent a value, command or step.
   - Keep our own content: the Corrections and Gaps sections, Known Issues, troubleshooting rows and everything that came
     from internal sources. If the page now contradicts something we deliberately corrected, do NOT choose: leave the page
     flagged and explain in your report.
   - Keep the guide template (see `app/kb/lint.py`): front matter, `{{sdk_version}}` placeholder, step numbering and
     headings. Steps that other files point to (for example "step 11") must still exist.
4. Update what is built from the guide, in the same change:
   - `knowledge_base/step_summaries/<platform>.yaml`: the `do` line and the `evidence` text of every step you changed. Evidence
     must be exact text that still appears in that step of the guide.
   - `knowledge_base/faq.yaml`: answers and `evidence` for any FAQ item resting on a changed guide line.
   - `knowledge_base/requirements.yaml` and `prerequisites.yaml` when a minimum version or prerequisite changed.
   - `knowledge_base/anchors.yaml` when a key fact itself changed (page text and guide text).
5. When the page is fully handled, mark it reviewed: `uv run python -m app.sync accept <slug>`. Do this ONLY for pages you
   are sure about. Pages you leave flagged stay on the warning list for a person.

## Then make every check pass
Run these until all are green. Fix what they report; do not weaken a check, delete a test or loosen an evidence text just to
get green.
1. `uv run pytest -q` (guide template, step texts, FAQ evidence, prerequisites, kit tests)
2. `uv run python -m app.kb.lint`
3. `uv run python -m evals.audit_kb`
4. `uv run python -m app.sync check` (key facts on the online pages and in the guides)

You have at most 5 rounds of fix-and-rerun. If something is still red after that, stop and say exactly which check fails and why.

## Rules
- Only change files under `knowledge_base/` (and `evals/deep/*.yaml` or `evals/golden.yaml` when an expected answer changed).
  Never touch `app/`, `web/`, `tests/` or this runbook.
- Do not run git commit, push, merge, checkout or branch commands. The watcher commits your work.
- Do not mark a page reviewed that you only partly handled.

## Your final reply (it becomes the review summary)
Keep it short and plain:
- **Changed:** per page, what changed online and which of our files you edited (file and what).
- **Left for a person:** each page you did not accept and why (contradiction, unclear, too large).
- **Checks:** each of the four checks, green or red.

## Cluster Base URLs and SSL keys come from Confluence, not the docs
The Base URL table in `_shared/prerequisites.md` and the region cards are checked against `knowledge_base/clusters.yaml`, a copy of
an internal Confluence page. Never change those URLs because a public docs page says something different, and never add an SSL
key to a guide. If `uv run python -m app.sync check` reports a cluster problem you did not cause, leave it and say so in your report.

## In-app messaging is not part of what we offer
It was removed from the product on purpose. If a changed page mentions in-app messages, do NOT add them back to a guide, the
FAQ, the step texts or the prerequisites, and never add an `inapp` module.
