"""A feature that was removed from the product must not break onboardings saved before it was removed."""

from app.graph.state import IntegrationProfile


def test_a_saved_profile_that_chose_a_removed_feature_still_loads_without_it():
    profile = IntegrationProfile.model_validate({"company": "Old", "modules": ["core", "inapp", "push"]})
    assert profile.modules == ["core", "push"]


def test_a_profile_with_only_a_removed_feature_asks_for_modules_again():
    profile = IntegrationProfile.model_validate({"modules": ["inapp"]})
    assert profile.modules == [] and "modules" in profile.missing_required()


def test_an_unknown_feature_is_still_rejected():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        IntegrationProfile.model_validate({"modules": ["teleport"]})


def test_old_region_values_become_their_cluster_and_unknown_ones_are_asked_again():
    from app.graph.state import REGION_LABELS, normalize_region
    from app.tools.profile import ProfileUpdate

    assert IntegrationProfile.model_validate({"region": "IN"}).region == "IN_APAC"
    assert IntegrationProfile.model_validate({"region": "US"}).region == "NA"
    assert IntegrationProfile.model_validate({"region": "ME"}).region is None  # no cluster for it: asked again
    assert ProfileUpdate(region="US").region == "NA" and ProfileUpdate(region="ME").region is None
    assert IntegrationProfile.model_validate({"region": "SG_APAC2"}).region == "SG_APAC2"
    assert normalize_region("EU") == "EU" and normalize_region("nonsense") is None and normalize_region(None) is None
    assert set(REGION_LABELS) == {"IN_APAC", "SEA", "EU", "SG_APAC2", "NA"}
    assert REGION_LABELS["SG_APAC2"] == "Asia / SG / APAC2" and REGION_LABELS["NA"] == "North America"


def test_the_kit_names_the_cluster_not_a_code():
    from pathlib import Path

    from app.kb.guide import build_guide

    profile = IntegrationProfile.model_validate(
        {"company": "X", "platforms": [{"platform": "web", "config_mode": "direct"}], "modules": ["core"], "environment": "uat", "region": "NA", "customer_id_type": "mobile", "confirmed": True}
    )
    guide = build_guide(profile, Path("knowledge_base"))
    assert "| Region | North America |" in guide
