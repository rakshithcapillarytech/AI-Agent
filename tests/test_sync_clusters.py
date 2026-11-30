"""The Base URLs and region cards are checked against the Confluence cluster table (kept as knowledge_base/clusters.yaml)."""

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from app.config import ROOT
from app.sync.clusters import (
    check_clusters,
    fingerprint,
    load_reference,
    parse_update,
    write_reference,
)

KEY_A, KEY_B = "A" * 43 + "=", "B" * 43 + "="
ROWS = [
    {"id": "IN_APAC", "label": "IN / APAC", "base_url": "https://mapp-incrm.api.capillarytech.com/", "ssl_key": KEY_A, "expires": "2027-03-28", "reminder": "2027-03-18"},
    {"id": "SEA", "label": "SEA", "base_url": "https://mapp-seacrm.api.capillarytech.com/", "ssl_key": KEY_B, "expires": "2027-01-29", "reminder": "2027-01-19"},
]
GUIDE = """### Base URL by cluster

| Cluster | Base URL |
|---|---|
| IN / APAC | `https://mapp-incrm.api.capillarytech.com/` |
| SEA | `https://mapp-seacrm.api.capillarytech.com/` |

### SSL public key: it expires
"""
TODAY = date(2026, 11, 30)


@pytest.fixture
def kb(tmp_path):
    (tmp_path / "kb" / "_shared").mkdir(parents=True)
    (tmp_path / "kb" / "_shared" / "prerequisites.md").write_text(GUIDE, encoding="utf-8")
    write_reference(tmp_path / "kb", "https://confluence.example/page", ROWS, today=TODAY)
    return tmp_path / "kb"


def test_the_real_reference_matches_our_guide_the_portal_and_the_models():
    report = check_clusters(ROOT / "knowledge_base", today=date(2026, 11, 30))
    assert report.ok, report.problems
    assert report.checked == 5


def test_ssl_keys_are_stored_only_as_fingerprints(kb):
    text = (kb / "clusters.yaml").read_text(encoding="utf-8")
    assert KEY_A not in text and KEY_B not in text and fingerprint(KEY_A) in text
    _, clusters = load_reference(kb)
    assert [c.id for c in clusters] == ["IN_APAC", "SEA"] and clusters[1].expires == date(2027, 1, 29)


def test_a_matching_guide_passes(kb):
    report = check_clusters(kb, today=TODAY)
    assert report.ok and report.warnings == [] and report.checked == 2


def test_a_changed_wrong_or_missing_url_in_the_guide_is_a_problem(kb):
    guide = kb / "_shared" / "prerequisites.md"
    guide.write_text(GUIDE.replace("mapp-incrm", "mapp-oldcrm"), encoding="utf-8")
    assert any("mapp-oldcrm" in p and "IN / APAC" in p for p in check_clusters(kb, today=TODAY).problems)
    guide.write_text(GUIDE.replace("| SEA | `https://mapp-seacrm.api.capillarytech.com/` |\n", ""), encoding="utf-8")
    assert any("no Base URL row for the cluster 'SEA'" in p for p in check_clusters(kb, today=TODAY).problems)
    guide.write_text(GUIDE + "", encoding="utf-8")
    guide.write_text(GUIDE.replace("### SSL", "| ME | `https://x.example/` |\n\n### SSL").replace("\n\n| ME", "\n| ME"), encoding="utf-8")
    assert any("not on the Confluence page" in p for p in check_clusters(kb, today=TODAY).problems)


def test_a_slash_or_spacing_difference_in_the_label_is_not_a_difference(kb):
    write_reference(kb, "s", [{**ROWS[0], "label": "IN/APAC"}, ROWS[1]], today=TODAY)
    assert check_clusters(kb, today=TODAY).ok


def test_an_ssl_key_in_a_guide_must_be_a_current_key_from_the_page(kb):
    (kb / "_shared" / "extra.md").write_text(f"The key is {KEY_A}.", encoding="utf-8")
    assert check_clusters(kb, today=TODAY).ok  # a current key
    (kb / "_shared" / "extra.md").write_text("The key is " + "C" * 43 + "=.", encoding="utf-8")
    assert any("not a current key" in p for p in check_clusters(kb, today=TODAY).problems)


def test_expiry_typos_and_old_references_are_warnings_not_failures(kb):
    soon = check_clusters(kb, today=date(2027, 1, 10))
    assert soon.ok and any("SEA" in w and "expires in 19 days" in w for w in soon.warnings)
    gone = check_clusters(kb, today=date(2027, 2, 15))
    assert gone.ok and any("SEA" in w and "expired" in w for w in gone.warnings) and any("days ago" in w for w in gone.warnings) is False
    write_reference(kb, "s", [{**ROWS[1], "reminder": "2025-12-30"}, ROWS[0]], today=TODAY)
    assert any("probably a typo" in w for w in check_clusters(kb, today=TODAY).warnings)
    assert any("last checked" in w for w in check_clusters(kb, today=date(2027, 6, 1)).warnings)


def test_a_missing_or_empty_reference_fails_loudly(tmp_path):
    assert any("missing" in p for p in check_clusters(tmp_path, today=TODAY).problems)
    (tmp_path / "clusters.yaml").write_text(yaml.safe_dump({"clusters": []}), encoding="utf-8")
    assert any("no clusters" in p for p in check_clusters(tmp_path, today=TODAY).problems)


def test_the_update_input_is_checked():
    source, rows = parse_update(json.dumps({"source": "s", "clusters": ROWS}))
    assert source == "s" and len(rows) == 2
    with pytest.raises(ValueError, match="no ssl_key"):
        parse_update(json.dumps({"clusters": [{**ROWS[0], "ssl_key": ""}]}))
    with pytest.raises(json.JSONDecodeError):
        parse_update("not json")


def test_the_region_cards_and_models_are_part_of_the_check(tmp_path):
    repo = tmp_path / "repo"
    (repo / "kb" / "_shared").mkdir(parents=True)
    (repo / "web" / "src" / "lib").mkdir(parents=True)
    (repo / "kb" / "_shared" / "prerequisites.md").write_text(GUIDE, encoding="utf-8")
    write_reference(repo / "kb", "s", ROWS, today=TODAY)
    catalog = repo / "web" / "src" / "lib" / "catalog.ts"
    cards = 'export const REGIONS: X[] = [\n  { id: "IN_APAC", label: "IN / APAC", hint: "mapp-incrm.api.capillarytech.com" },\n  { id: "SEA", label: "SEA", hint: "mapp-seacrm.api.capillarytech.com" },\n];\n'
    catalog.write_text(cards, encoding="utf-8")
    assert check_clusters(repo / "kb", repo, today=TODAY).ok
    catalog.write_text(cards.replace("mapp-seacrm", "mapp-wrong"), encoding="utf-8")
    assert any("mapp-wrong" in p for p in check_clusters(repo / "kb", repo, today=TODAY).problems)
    catalog.write_text(cards.replace('  { id: "SEA", label: "SEA", hint: "mapp-seacrm.api.capillarytech.com" },\n', ""), encoding="utf-8")
    assert any("no region card for the cluster 'SEA'" in p for p in check_clusters(repo / "kb", repo, today=TODAY).problems)
    assert Path(catalog).exists()
