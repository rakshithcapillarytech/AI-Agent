"""Graph state and the domain models stored in it.

State values are kept as plain dicts (model_dump) so the Postgres checkpointer serialises them
without custom type registration; validate with the Pydantic models when reading.
"""

from typing import Literal

from langgraph.graph import MessagesState
from pydantic import BaseModel, field_validator

Phase = Literal["discovery", "prerequisites", "integration", "verification", "done"]
Platform = Literal["android", "ios", "react-native", "flutter", "web"]
ConfigMode = Literal["firebase", "direct"]
Module = Literal["core", "push", "inbox_api", "inbox_ui", "visitor", "gamification", "multi_account"]
# The Capillary cluster the client's org lives on. It decides the Hydra endpoint and SSL key (knowledge_base/_shared/prerequisites.md).
Region = Literal["IN_APAC", "SEA", "EU", "SG_APAC2", "NA"]
REGION_LABELS = {"IN_APAC": "IN / APAC", "SEA": "SEA", "EU": "EU", "SG_APAC2": "Asia / SG / APAC2", "NA": "North America"}
# The portal used to ask for IN / US / ME. IN and US are the same places as these clusters; ME has no cluster, so it is asked again.
LEGACY_REGIONS = {"IN": "IN_APAC", "US": "NA"}


def normalize_region(value):
    """A region value as the portal now understands it: old IN / US become their cluster, anything unknown (ME) becomes None."""
    value = LEGACY_REGIONS.get(value, value)
    return value if value in REGION_LABELS else None


RETIRED_MODULES = {"inapp"}  # no longer offered; profiles saved earlier may still list them


class PlatformDetails(BaseModel):
    platform: Platform
    config_mode: ConfigMode | None = None
    language: str | None = None  # e.g. kotlin, java, swift-uikit, swiftui, objc, typescript
    framework_version: str | None = None
    package_manager: str | None = None  # e.g. spm, cocoapods, gradle, npm, yarn, pnpm, bun
    notes: str | None = None  # custom Application class, customised AppDelegate, CSP, sub-path…


class IntegrationProfile(BaseModel):
    company: str | None = None
    platforms: list[PlatformDetails] = []
    modules: list[Module] = []
    environment: Literal["uat", "production"] | None = None
    region: Region | None = None
    customer_id_type: Literal["mobile", "email", "externalId", "InTouchUserId", "FCMToken"] | None = None
    contacts: list[str] = []
    go_live_date: str | None = None
    confirmed: bool = False

    @field_validator("region", mode="before")
    @classmethod
    def _old_region_values(cls, value):
        return normalize_region(value) if value is not None else None

    @field_validator("modules", mode="before")
    @classmethod
    def _drop_retired_modules(cls, value):
        """Onboardings saved before a feature was removed still load: the removed feature is simply left out."""
        if isinstance(value, list):
            return [m for m in value if m not in RETIRED_MODULES]
        return value

    def missing_required(self) -> list[str]:
        missing = []
        if not self.platforms:
            missing.append("platforms")
        missing += [
            f"config_mode for {p.platform}" for p in self.platforms if p.config_mode is None
        ]
        if not self.modules:
            missing.append("modules")
        for field in ("environment", "region", "customer_id_type"):
            if getattr(self, field) is None:
                missing.append(field)
        return missing


PrereqStatus = Literal["pending", "provided", "verified", "not_applicable"]


class PrereqItem(BaseModel):
    """One checklist entry, built from knowledge_base/prerequisites.yaml (app/rules)."""

    id: str
    title: str
    owner: Literal["client", "capillary"]
    status: PrereqStatus = "pending"
    blocking: bool = True
    value: str | None = None  # only for non-secret identifiers the client states (e.g. bundle ID)
    how: str = ""
    source: str = ""
    validator: Literal["google_services_json", "google_service_info_plist"] | None = None  # uploadable file


class OnboardingState(MessagesState):
    phase: Phase
    profile: dict  # IntegrationProfile.model_dump()
    prerequisites: list[dict]  # PrereqItem.model_dump() each
    loaded_files: list[str]  # knowledge_base-relative paths loaded into the prompt
    plan_steps: list[str]  # "file › step heading", built when integration starts
    current_step: int
    verified: bool  # the client confirmed every verification check
    open_issue: dict | None  # {"problem", "attempts", "tried"} while troubleshooting
    resolved_issues: list[dict]  # fixes the client confirmed; become issue drafts for review
    doc_gaps: list[dict]  # questions the knowledge couldn't answer; reported to the admin
