"""What the app can say about how fresh its knowledge is. Everything here is read-only and never raises."""

from datetime import datetime
from pathlib import Path

from app.sync.anchors import check_anchors, failing
from app.sync.impact import changed_pages, pages_by_guide, store_for, unmapped_pages
from app.sync.models import SOURCES_FILE, load_config


def last_checked(store, manifest) -> datetime | None:
    """When the online docs were last read successfully: the last run's end, else the snapshot's own date."""
    last = store.read_json("last-run.json") or {}
    if last.get("index_ok") and last.get("finished_at"):
        try:
            return datetime.fromisoformat(last["finished_at"])
        except ValueError:
            pass
    return manifest.synced_at


def sync_status(kb_dir: Path) -> dict:
    """Overview for the admin screen and the portal footer."""
    try:
        if not (kb_dir / SOURCES_FILE).is_file():
            return {"synced": False, "reason": "no sources.yaml"}
        config = load_config(kb_dir)
        store = store_for(config, kb_dir)
        manifest = store.load()
        if not manifest.pages:
            return {"synced": False, "reason": "no snapshot yet; run `python -m app.sync run`"}
        results = check_anchors(kb_dir, store)
        bad = failing(results)
        changed = changed_pages(manifest)
        return {
            "synced": True,
            "source": config.source,
            "base_url": config.base_url,
            "synced_at": (checked.isoformat() if (checked := last_checked(store, manifest)) else None),
            "snapshot_at": manifest.synced_at.isoformat() if manifest.synced_at else None,
            "pages": len([p for p in manifest.pages.values() if not p.removed]),
            "changed": [
                {
                    "slug": s,
                    "title": manifest.pages[s].title,
                    "url": manifest.pages[s].url.removesuffix(".md"),
                    "updated_at": manifest.pages[s].updated_at,
                    "reviewed_updated_at": manifest.pages[s].reviewed_updated_at,
                    "guides": config.guides_for_page(s),
                    "has_diff": store.read_reviewed(s) is not None,
                }
                for s in changed
            ],
            "removed": sorted(s for s, p in manifest.pages.items() if p.removed),
            "unmapped": unmapped_pages(config, manifest),
            "stale_guides": {g: pages for g in config.guides if (pages := pages_by_guide(config, manifest, g))},
            "anchors": {
                "total": len(results),
                "failing": [
                    {
                        "id": r.anchor.id,
                        "fact": r.anchor.fact,
                        "page": r.anchor.page,
                        "problem": "no longer on the online page" if r.online is not True else "missing from "
                        + ", ".join(g for g, ok in r.guides.items() if not ok),
                    }
                    for r in bad
                ],
            },
            "last_run": store.read_json("last-run.json"),
            "last_proposal": store.read_json("last-proposal.json"),
        }
    except Exception as error:  # noqa: BLE001  # status must never break a page
        return {"synced": False, "reason": f"{type(error).__name__}: {error}"}


def _auto_applied_notice(store, guide_files: list[str]) -> list[str]:
    """Say so when steps in these guides were rewritten automatically from the online docs and nobody has confirmed them yet."""
    from app.sync.rewrite import unconfirmed

    mine = [e for e in unconfirmed(store) if not e["files"] or set(e["files"]) & set(guide_files)]
    mine = [e for e in mine if e["files"]]
    if not mine:
        return []
    when = max(e["applied_at"] for e in mine)[:10]
    pages = ", ".join(f"`{s}`" for s in sorted({e["slug"] for e in mine}))
    return [
        (
            f"> ℹ️ Some steps in this guide were updated automatically from Capillary's online docs on {when} ({pages}) "
            "and have not yet been read by a Capillary person. If a step doesn't work as written, "
            "check the online page or ask your Capillary contact."
        )
    ]


def source_notice(kb_dir: Path, guide_files: list[str]) -> list[str]:
    """Lines for the top of a client's guide: when the guides were last checked against Capillary's online docs, and a
    warning if a page they are built from has changed since a person reviewed it. Empty when there is no snapshot."""
    try:
        if not (kb_dir / SOURCES_FILE).is_file():
            return []
        config = load_config(kb_dir)
        store = store_for(config, kb_dir)
        manifest = store.load()
        checked = last_checked(store, manifest)
        if not manifest.pages or not checked:
            return []
        auto = _auto_applied_notice(store, guide_files)
        stale = sorted({s for g in guide_files for s in pages_by_guide(config, manifest, g)})
        lines = [f"Checked against Capillary's online developer docs on {checked.date().isoformat()}."]
        lines += auto
        if stale:
            names = ", ".join(f"`{s}`" for s in stale)
            lines.append(
                f"> ⚠️ These online pages changed after this guide was last reviewed, so some details may be out of date: {names}. "
                "Confirm anything important with your Capillary contact."
            )
        return lines
    except Exception:  # noqa: BLE001  # a freshness note must never break a guide download
        return []
