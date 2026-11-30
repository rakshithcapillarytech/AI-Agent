"""Check our Base URLs and the portal's cluster choices against Capillary's Confluence page "Hydra API endPoint and SSL Key
for various clusters" (the source of truth for each cluster's Hydra endpoint, SSL public key and the key's expiry).

The page needs a Confluence sign-in, so nothing here can fetch it by itself. A person (or a Claude Code session signed in
to Confluence) copies its table into `knowledge_base/clusters.yaml` with `python -m app.sync clusters update`. That file is
the checked reference; `python -m app.sync check` then verifies against it that:
  - the Base URL table in `_shared/prerequisites.md` has exactly these clusters and URLs,
  - the portal's region cards (`web/src/lib/catalog.ts`) and the profile's regions (`app/graph/state.py`) match,
  - and it warns when a key is about to expire, a reminder date looks wrong, or the reference is old.
SSL keys are stored only as SHA-256 fingerprints: enough to notice a rotation, and clients never see them from us.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

CLUSTERS_FILE = "clusters.yaml"
GUIDE = "_shared/prerequisites.md"
CATALOG = Path("web/src/lib/catalog.ts")
WARN_DAYS_BEFORE_EXPIRY = 30
STALE_AFTER_DAYS = 120
_SSL_PIN = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])")  # the shape of a SHA-256 certificate pin
_NOT_SCANNED = ("source/", "audits/", "CHANGELOG.md", "REVIEW.md", CLUSTERS_FILE)
MAX_REMINDER_LEAD_DAYS = 120  # a reminder much earlier than that is probably a typo on the page


@dataclass
class Cluster:
    id: str  # the portal's region id
    label: str  # as written on the page
    base_url: str
    ssl_key_sha256: str
    expires: date
    reminder: date | None = None


@dataclass
class ClusterReport:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems


def _norm_label(label: str) -> str:
    return re.sub(r"[\s/]+", "", label).lower()


def _norm_url(url: str) -> str:
    return url.strip().strip("`").rstrip("/").lower()


def fingerprint(ssl_key: str) -> str:
    return hashlib.sha256(ssl_key.strip().encode("utf-8")).hexdigest()


def load_reference(kb_dir: Path) -> tuple[dict, list[Cluster]]:
    path = kb_dir / CLUSTERS_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    clusters = [
        Cluster(c["id"], c["label"], c["base_url"], c["ssl_key_sha256"], date.fromisoformat(str(c["expires"])), date.fromisoformat(str(c["reminder"])) if c.get("reminder") else None)
        for c in data.get("clusters", [])
    ]
    return data, clusters


def write_reference(kb_dir: Path, source_url: str, rows: list[dict], today: date | None = None) -> list[Cluster]:
    """Store the page's table. `rows`: id, label, base_url, ssl_key (the real key, hashed here and not kept), expires, reminder (ISO dates)."""
    clusters = []
    for r in rows:
        clusters.append(Cluster(r["id"], r["label"], r["base_url"].strip(), fingerprint(r["ssl_key"]), date.fromisoformat(r["expires"]), date.fromisoformat(r["reminder"]) if r.get("reminder") else None))
    out = {
        "source": source_url,
        "checked_on": (today or date.today()).isoformat(),
        "note": "Copied from the Confluence page by `python -m app.sync clusters update`. SSL keys are kept only as SHA-256 fingerprints.",
        "clusters": [
            {"id": c.id, "label": c.label, "base_url": c.base_url, "ssl_key_sha256": c.ssl_key_sha256, "expires": c.expires.isoformat(), **({"reminder": c.reminder.isoformat()} if c.reminder else {})}
            for c in clusters
        ],
    }
    (kb_dir / CLUSTERS_FILE).write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return clusters


def _guide_rows(text: str) -> dict[str, str]:
    block = re.search(r"### Base URL by cluster\n(.*?)(?=\n### |\Z)", text, re.DOTALL)
    rows = {}
    for line in (block.group(1) if block else "").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 2 and cells[0] not in ("Cluster", "---") and not set(cells[0]) <= {"-", " "}:
            rows[_norm_label(cells[0])] = _norm_url(cells[1])
    return rows


def _catalog_regions(text: str) -> dict[str, str]:
    start = text.find("export const REGIONS")
    block = text[start : text.find("];", start)] if start >= 0 else ""
    return {m.group(1): m.group(3) for m in re.finditer(r'\{\s*id:\s*"(\w+)",\s*label:\s*"([^"]+)",\s*hint:\s*"([^"]+)"', block)}


def check_clusters(kb_dir: Path, repo_root: Path | None = None, today: date | None = None) -> ClusterReport:
    report = ClusterReport()
    today = today or date.today()
    repo_root = repo_root or kb_dir.parent
    if not (kb_dir / CLUSTERS_FILE).is_file():
        report.problems.append(f"{CLUSTERS_FILE} is missing: run `python -m app.sync clusters update`")
        return report
    data, clusters = load_reference(kb_dir)
    report.checked = len(clusters)
    if not clusters:
        report.problems.append(f"{CLUSTERS_FILE} lists no clusters")
        return report

    guide = kb_dir / GUIDE
    if guide.is_file():
        rows = _guide_rows(guide.read_text(encoding="utf-8"))
        for c in clusters:
            have = rows.get(_norm_label(c.label))
            if have is None:
                report.problems.append(f"{GUIDE}: no Base URL row for the cluster '{c.label}'")
            elif have != _norm_url(c.base_url):
                report.problems.append(f"{GUIDE}: '{c.label}' has {have} but Confluence says {_norm_url(c.base_url)}")
        extra = set(rows) - {_norm_label(c.label) for c in clusters}
        if extra:
            report.problems.append(f"{GUIDE}: Base URL rows for clusters that are not on the Confluence page: {', '.join(sorted(extra))}")

    catalog = repo_root / CATALOG
    if catalog.is_file():
        cards = _catalog_regions(catalog.read_text(encoding="utf-8"))
        by_id = {c.id: c for c in clusters}
        for rid, host in cards.items():
            if rid not in by_id:
                report.problems.append(f"{CATALOG}: region '{rid}' is not a cluster on the Confluence page")
            elif host.lower() not in _norm_url(by_id[rid].base_url):
                report.problems.append(f"{CATALOG}: region '{rid}' shows {host} but its Base URL is {by_id[rid].base_url}")
        for rid in by_id.keys() - cards.keys():
            report.problems.append(f"{CATALOG}: no region card for the cluster '{by_id[rid].label}'")

    state = repo_root / "app" / "graph" / "state.py"
    if state.is_file():
        from app.graph.state import REGION_LABELS

        ours = {rid: _norm_label(label) for rid, label in REGION_LABELS.items()}
        theirs = {c.id: _norm_label(c.label) for c in clusters}
        if ours != theirs:
            report.problems.append(f"app/graph/state.py REGION_LABELS {sorted(ours.items())} differ from the Confluence clusters {sorted(theirs.items())}")

    known = {c.ssl_key_sha256 for c in clusters}
    for path in sorted(kb_dir.rglob("*")):
        rel = path.relative_to(kb_dir).as_posix()
        if path.suffix not in (".md", ".yaml") or not path.is_file() or rel.startswith(_NOT_SCANNED[:2]) or rel in _NOT_SCANNED[2:]:
            continue
        for pin in set(_SSL_PIN.findall(path.read_text(encoding="utf-8"))):
            if fingerprint(pin) not in known:
                report.problems.append(f"{rel} contains an SSL key ({pin[:8]}…) that is not a current key on the Confluence page")
    for c in clusters:
        days = (c.expires - today).days
        if days < 0:
            report.warnings.append(f"'{c.label}': the SSL key expired on {c.expires}; check the page for the new key")
        elif days <= WARN_DAYS_BEFORE_EXPIRY:
            report.warnings.append(f"'{c.label}': the SSL key expires in {days} days ({c.expires})")
        if c.reminder and (c.expires - c.reminder).days > MAX_REMINDER_LEAD_DAYS:
            report.warnings.append(f"'{c.label}': the page's reminder date ({c.reminder}) is far before its expiry ({c.expires}); probably a typo on the page")
    try:
        age = (today - date.fromisoformat(str(data.get("checked_on")))).days
        if age > STALE_AFTER_DAYS:
            report.warnings.append(f"{CLUSTERS_FILE} was last checked against Confluence {age} days ago; refresh it")
    except ValueError:
        report.warnings.append(f"{CLUSTERS_FILE} has no valid checked_on date")
    return report


def parse_update(text: str) -> tuple[str, list[dict]]:
    """The JSON a person pastes to `clusters update`: {"source": url, "clusters": [{id, label, base_url, ssl_key, expires, reminder}]}"""
    data = json.loads(text)
    rows = data["clusters"]
    for r in rows:
        for key in ("id", "label", "base_url", "ssl_key", "expires"):
            if not r.get(key):
                raise ValueError(f"cluster {r.get('label') or r.get('id') or '?'} has no {key}")
    return data.get("source", ""), rows
