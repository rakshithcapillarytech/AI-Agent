"""Command line for the docs sync.

    uv run python -m app.sync run              fetch the online docs, update the snapshot, write the reviewer's report
    uv run python -m app.sync status           what is fresh, what changed, which facts fail
    uv run python -m app.sync check            check the key facts only (exit 1 if any fail): good for CI
    uv run python -m app.sync clusters check   Base URLs and region cards against the Confluence page's cluster table
    uv run python -m app.sync clusters update  refresh that reference from the page (JSON on stdin; see app/sync/clusters.py)
    uv run python -m app.sync report           print the reviewer's report from the current snapshot
    uv run python -m app.sync accept --all     mark pages as reviewed (after updating the guides)
    uv run python -m app.sync accept SLUG...   mark some pages as reviewed
    uv run python -m app.sync draft            AI-drafted suggestions for the changed pages (needs an API key)
    uv run python -m app.sync propose          fetch, then prepare the update on git branches (nothing reaches your branch)
    uv run python -m app.sync update           propose, and merge it when the checks pass: new versions AND changed steps or
                                               wording update the guides by themselves (a model proposes exact edits, code
                                               checks them against the page, then the tests and key facts must pass)
    uv run python -m app.sync watch            what a daily schedule runs: check the docs; if something changed, prepare an update on
                                               a branch with Claude (your own sign-in) for you to review. Never merges or pushes.
    uv run python -m app.sync review           show the update that is waiting for you
    uv run python -m app.sync adopt            merge the reviewed update into your branch (fast-forward only)
    uv run python -m app.sync discard          throw the waiting update away
    uv run python -m app.sync install-schedule set up the daily macOS job (launchd); uninstall-schedule removes it
    uv run python -m app.sync confirm          a person has read the automatic text updates: clients' guides stop saying so
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from app.config import get_settings
from app.sync.anchors import check_anchors, failing
from app.sync.impact import store_for
from app.sync.models import load_config
from app.sync.report import build_report, write_report
from app.sync.service import run_and_report
from app.sync.status import sync_status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.sync", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--fail-on-changes", action="store_true", help="exit 1 if pages changed or a key fact fails")
    status_cmd = sub.add_parser("status")
    status_cmd.add_argument("--json", action="store_true", help="print the full status as JSON")
    sub.add_parser("watch")
    sub.add_parser("review")
    adopt_cmd = sub.add_parser("adopt")
    adopt_cmd.add_argument("--force", action="store_true", help="merge even though the checks did not pass")
    sub.add_parser("discard")
    schedule = sub.add_parser("install-schedule")
    schedule.add_argument("--hour", type=int, default=9)
    schedule.add_argument("--minute", type=int, default=0)
    sub.add_parser("uninstall-schedule")
    sub.add_parser("check")
    clusters_cmd = sub.add_parser("clusters")
    clusters_cmd.add_argument("action", choices=["check", "update"])
    sub.add_parser("report")
    accept = sub.add_parser("accept")
    accept.add_argument("slugs", nargs="*")
    accept.add_argument("--all", action="store_true")
    sub.add_parser("draft")
    sub.add_parser("confirm")
    for name in ("propose", "update"):
        p = sub.add_parser(name)
        p.add_argument("--no-fetch", action="store_true", help="use the snapshot as it is")
        p.add_argument("--no-text", action="store_true", help="only update values; leave changed steps and wording to a person")
        p.add_argument("--draft", action="store_true", help="also write AI-drafted suggestions for changes a person must handle")
    args = parser.parse_args(argv)

    kb = get_settings().knowledge_base_dir
    config = load_config(kb)
    store = store_for(config, kb)

    if args.command == "run":
        result = run_and_report(kb)
        print(
            f"fetched {result.fetched} pages: {len(result.added)} new, {len(result.changed)} changed, {result.unchanged} unchanged, "
            f"{len(result.removed)} removed, {len(result.followed)} found through links, {len(result.failed)} failed"
        )
        for slug, why in result.failed.items():
            print(f"  failed {slug}: {why}")
        if not result.index_ok:
            return 2
        status = sync_status(kb)
        print(f"{len(status['changed'])} pages to review, {len(status['anchors']['failing'])} key facts failing; report: {store.root / 'CHANGES.md'}")
        if args.fail_on_changes and (status["changed"] or status["anchors"]["failing"]):
            return 1
        return 0

    if args.command == "status":
        status = sync_status(kb)
        if args.json:
            print(json.dumps(status, default=str))
            return 0 if status["synced"] else 1
        if not status["synced"]:
            print(status.get("reason", "not synced"))
            return 1
        print(f"synced {status['synced_at']}: {status['pages']} pages, {len(status['changed'])} changed since review, "
              f"{len(status['stale_guides'])} guides need review, {len(status['anchors']['failing'])}/{status['anchors']['total']} key facts failing")
        for c in status["changed"]:
            print(f"  changed: {c['slug']} ({c['reviewed_updated_at']} -> {c['updated_at']}) -> {', '.join(c['guides']) or 'no guide'}")
        for a in status["anchors"]["failing"]:
            print(f"  fact: {a['fact']} [{a['problem']}]")
        return 0

    if args.command == "check":
        bad = failing(check_anchors(kb, store))
        for r in bad:
            where = "online page" if r.online is not True else "guides"
            print(f"FAIL {r.anchor.id}: {r.anchor.fact} ({where})")
        print(f"{len(bad)} of {len(check_anchors(kb, store))} key facts failing")
        cluster_ok = _print_clusters(kb)
        return 1 if bad or not cluster_ok else 0

    if args.command == "clusters":
        if args.action == "check":
            return 0 if _print_clusters(kb) else 1
        from app.sync.clusters import parse_update, write_reference

        try:
            source, rows = parse_update(sys.stdin.read())
        except (ValueError, KeyError) as error:
            print(f"couldn't read the cluster table: {error}")
            return 3
        written = write_reference(kb, source, rows)
        print(f"saved {len(written)} clusters to knowledge_base/clusters.yaml (SSL keys kept only as fingerprints)")
        return 0 if _print_clusters(kb) else 1

    if args.command == "report":
        print(build_report(kb))
        return 0

    if args.command == "accept":
        if not args.all and not args.slugs:
            parser.error("give page slugs or --all")
        manifest = store.load()
        done = store.accept(manifest, None if args.all else args.slugs)
        store.save(manifest)
        write_report(kb)
        print(f"marked {len(done)} pages as reviewed")
        return 0

    if args.command in ("propose", "update"):
        from app.sync.propose import ProposalError, propose

        drafter = None
        if args.draft:
            from app.sync.draft import draft_proposals
            from app.sync.rewrite import as_model, default_asker

            drafter = lambda kb_dir: draft_proposals(kb_dir, as_model(default_asker()))
        asker = None
        if not args.no_text and config.auto_update.text_changes:
            try:
                from app.sync.rewrite import default_asker

                asker = default_asker()  # always Claude (API key or the `claude` command); never the portal's Gemini
            except Exception as error:  # noqa: BLE001  # no API key: values still update, text changes wait for a person
                print(f"text changes will wait for a person: Claude is not available ({error}). Set ANTHROPIC_API_KEY or install the `claude` command.")
        try:
            result = propose(kb.parent, kb, fetch=not args.no_fetch, merge=args.command == "update", drafter=drafter, asker=asker)
        except ProposalError as error:
            print(f"couldn't prepare the update: {error}")
            return 3
        print(f"{result.status}: {result.detail}".rstrip(": "))
        for item in result.applied:
            print(f"  updated {item['slug']}: {', '.join(item['values'])}")
        for item in result.text_applied:
            print(f"  rewrote for {item['slug']}: {', '.join(item['files']) or 'no file needed a change'}")
        for edit in result.edits:
            print(f"  edited {edit.path} ({edit.replacements})")
        for check in result.gate:
            print(f"  check {'ok' if check.ok else 'FAILED'}: {check.name}")
        for slug, why in result.needs_person.items():
            print(f"  needs a person: {slug} ({why})")
        if result.branch:
            print(f"  branch: {result.branch}")
        return 0 if result.status in ("nothing", "merged", "ready") else 1

    if args.command in ("watch", "review", "adopt", "discard", "install-schedule", "uninstall-schedule"):
        return _watch_command(args, kb.parent)

    if args.command == "confirm":
        from app.sync.rewrite import confirm_applied

        print(f"confirmed {confirm_applied(store)} automatic text updates")
        return 0

    if args.command == "draft":
        from app.sync.draft import draft_proposals
        from app.sync.rewrite import as_model, default_asker

        path = draft_proposals(kb, as_model(default_asker()))
        print(path or "nothing changed, no draft written")
        return 0
    return 1


def _print_clusters(kb: Path) -> bool:
    from app.sync.clusters import check_clusters

    report = check_clusters(kb)
    for problem in report.problems:
        print(f"FAIL cluster: {problem}")
    for warning in report.warnings:
        print(f"WARN cluster: {warning}")
    print(f"{len(report.problems)} problems, {len(report.warnings)} warnings in the {report.checked} cluster endpoints")
    return report.ok


def _watch_command(args, repo: Path) -> int:
    from app.sync import watch as w

    try:
        if args.command == "watch":
            result = w.watch(repo)
            print(f"{result.status}: {result.detail}".rstrip(": ").splitlines()[0])
            if result.branch:
                print(f"  branch: {result.branch}\n  summary: {result.summary or '-'}")
            for check in result.checks:
                print(f"  check {'ok' if check['ok'] else 'FAILED'}: {check['name']}")
            for slug in result.flagged:
                print(f"  needs a person: {slug}")
            return 0 if result.status in ("no-change", "ready", "partial", "waiting", "running") else 1
        if args.command == "review":
            print(w.review())
        elif args.command == "adopt":
            print(w.adopt(repo, force=args.force))
        elif args.command == "discard":
            print(w.discard(repo))
        elif args.command == "install-schedule":
            path = w.plist_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            w.watch_home().mkdir(parents=True, exist_ok=True)
            path.write_text(w.plist(repo, args.hour, args.minute), encoding="utf-8")
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], capture_output=True, check=False)
            done = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], capture_output=True, text=True, check=False)
            print(f"daily check at {args.hour:02d}:{args.minute:02d}" if not done.returncode else f"couldn't load the job: {done.stderr.strip()}")
            return done.returncode
        else:
            path = w.plist_path()
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], capture_output=True, check=False)
            path.unlink(missing_ok=True)
            print("daily check removed")
    except w.WatchError as error:
        print(f"{error}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
