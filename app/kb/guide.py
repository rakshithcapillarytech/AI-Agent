"""The downloadable integration guide: one Markdown file tailored to a client's profile.

The client attaches it to their own AI assistant (Claude, Cursor, ChatGPT …), so it carries its
own instructions and contains only the knowledge for their platforms and config modes.
"""

import re
from datetime import date
from pathlib import Path

import frontmatter

from app.graph.state import REGION_LABELS, IntegrationProfile
from app.kb.loader import files_for_profile, render_versions
from app.sync.status import source_notice


class GuideNotReady(Exception):
    """The profile doesn't yet say which platform files apply (e.g. Firebase is "not sure")."""


PLATFORM_LABELS = {
    "android": "Android (native)",
    "ios": "iOS (native)",
    "react-native": "React Native",
    "flutter": "Flutter",
    "web": "Web",
}
MODE_LABELS = {"firebase": "with Firebase", "direct": "without Firebase Remote Config"}
MODULE_LABELS = {
    "core": "User tracking (core)",
    "push": "Push notifications",
    "inbox_api": "Notification inbox",
    "inbox_ui": "Ready-made inbox screen",
    "visitor": "Guest users (visitor flow)",
    "gamification": "Gamification",
    "multi_account": "Several brands in one app (multi-account)",
}
CUSTOMER_ID_LABELS = {
    "mobile": "Mobile number",
    "email": "Email address",
    "externalId": "Your own customer ID (externalId)",
    "InTouchUserId": "Capillary user ID (InTouchUserId)",
    "FCMToken": "Device token (FCMToken)",
}
PLACEHOLDER_LEGEND = [
    ("{{account_id}}", "Account Id, from Capillary"),
    ("{{base_url}}", "Base URL, from Capillary"),
    ("{{ssl_public_key}}", "SSL public key, from Capillary (mobile only)"),
    ("{{org_id}}", "Org Id, from Capillary"),
    ("{{gamification_key}}", "Gamification write key, from Capillary"),
    ("{{gamification_region}}", "Gamification region (IN, US or ME), from Capillary"),
    ("{{gamification_base_url}}", "Gamification base URL, from Capillary (if provided)"),
    ("{{banner_id}} / {{embed_id}} / {{loyalty_id}}", "Gamification view IDs, from Capillary"),
    ("{{application_id}}", "Your Android application ID (package name)"),
    ("{{bundle_id}}", "Your iOS bundle ID"),
]

INSTRUCTIONS = """\
> **For the AI assistant reading this file.** You are helping a developer integrate Capillary's
> Hydra SDK (Experience+) into the app described above. Follow these rules:
> 1. Use **only** this file for SDK facts: method names, config keys, versions, file locations
>    and step order. Copy names exactly as written. If something isn't covered here, say so and
>    suggest asking Capillary. Don't fill the gap from general knowledge.
> 2. Each platform section applies only to that platform and mode. Never mix steps or keys
>    between sections.
> 3. `⚠️ Correction:` lines override everything else here: always use the **✅ Use** value and
>    never recommend the **❌ Don't use** value.
> 4. `⚠️ Gap:` lines mark things the documentation doesn't cover. Tell the developer and suggest
>    confirming with their Capillary contact.
> 5. `{{placeholders}}` are values Capillary or the developer supplies (see the table above).
>    Never invent values for them.
> 6. Never ask for secrets (GitHub tokens, private keys). They stay on the developer's machine.
> 7. Before writing any code, have the developer run the check in **Check your Capillary values before you
>    start** and tell you which lines say FAIL or WARN. Fix every FAIL first. The script reads the values from
>    a file on their machine and never prints secrets; don't ask them to paste Capillary keys into the chat."""

KEY_CHECK_SCRIPT = "_template/check-hydra-values.sh"
_MOBILE = {"android", "ios", "react-native", "flutter"}


def _required_values(profile: IntegrationProfile) -> list[str]:
    """The Capillary values this client's setup needs, by the names used in the check script."""
    platforms = {p.platform for p in profile.platforms}
    direct_native = any(p.platform in ("android", "ios", "react-native") and p.config_mode == "direct" for p in profile.platforms)
    modules = set(profile.modules)
    need = ["ACCOUNT_ID", "BASE_URL"]
    if platforms & _MOBILE:
        need.append("SSL_PUBLIC_KEY")
    if "web" in platforms or direct_native or "visitor" in modules or ("gamification" in modules and "ios" in platforms):
        need.append("ORG_ID")
    if "gamification" in modules:
        need += ["GAMIFICATION_KEY", "GAMIFICATION_REGION"]
        if platforms & {"flutter", "react-native", "web"}:
            need.append("GAMIFICATION_BASE_URL")
    if platforms & {"android", "flutter", "react-native"}:
        need += ["APPLICATION_ID", "APP_SHA256"] if "android" in platforms else ["APPLICATION_ID"]
    if platforms & {"ios", "flutter", "react-native"}:
        need.append("BUNDLE_ID")
    return need


def _key_check_section(profile: IntegrationProfile, kb_dir: Path) -> list[str]:
    """A script the developer runs on their own machine to test the values Capillary gave them, filled in for this setup."""
    script_path = kb_dir / KEY_CHECK_SCRIPT
    if not script_path.is_file():
        return []
    hosts, expected = "", ""
    try:
        from app.sync.clusters import load_reference

        _, clusters = load_reference(kb_dir)
        hosts = " ".join(re.sub(r"^https?://|[/:].*$", "", c.base_url) for c in clusters)
        expected = next((re.sub(r"^https?://|[/:].*$", "", c.base_url) for c in clusters if c.id == profile.region), "")
    except Exception:  # noqa: BLE001  # without the cluster list the script still checks everything else
        hosts = expected = ""
    script = (
        script_path.read_text(encoding="utf-8")
        .replace("__REQUIRED__", " ".join(_required_values(profile)))
        .replace("__EXPECTED_HOST__", expected)
        .replace("__KNOWN_HOSTS__", hosts)
    )
    return [
        "",
        "## Check your Capillary values before you start",
        "",
        (
            "A wrong, mistyped or expired Capillary value usually shows up much later, as an SDK that silently does nothing. "
            "This script tests what can be tested **on your own machine, before you write any code**."
        ),
        "",
        (
            "1. Save the script below as `check-hydra-values.sh` and fill in the values Capillary gave you between the single quotes (leave a value empty to skip it). "
            "The values stay in that file on your machine; don't paste keys into chat."
        ),
        (
            "2. Run `bash check-hydra-values.sh` (macOS, Linux, WSL or Git Bash; needs `openssl` and `curl`). On plain Windows, ask your AI "
            "assistant to write the same checks in PowerShell or Node."
        ),
        "3. Fix every line that says `FAIL`. `WARN` needs a look. `INFO` and `SKIP` need nothing.",
        "",
        "| Value | What the script can prove |",
        "|---|---|",
        "| Base URL | It is one of Capillary's cluster endpoints (and the cluster you chose), it answers over HTTPS, its certificate is trusted by this machine and not expired |",
        "| SSL public key | It is well-formed **and equals the key your Base URL serves right now** (the check that catches an expired or wrong key) |",
        "| Org Id, gamification region and URL | Form (Org Id is a number, region is IN, US or ME) and, for the URL, that it answers over HTTPS |",
        "| Application ID, SHA256, bundle ID | They are well-formed, and match `google-services.json` / `GoogleService-Info.plist` if the script finds them |",
        "| Account Id, gamification key | **Only that they are filled in and not a placeholder.** Capillary documents no format and no check endpoint, so only starting the SDK (the Verification section) proves them |",
        "",
        "```bash",
        script.rstrip(),
        "```",
    ]


_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^(#{1,5}) ")


def _demote_headings(markdown: str) -> str:
    """Push every heading one level down (outside code fences) so files nest under the guide."""
    out, in_fence = [], False
    for line in markdown.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence and _HEADING.match(line):
            line = "#" + line
        out.append(line)
    return "\n".join(out)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "client"


def guide_filename(profile: IntegrationProfile) -> str:
    platforms = "-".join(p.platform for p in profile.platforms)
    return f"hydra-integration-guide-{_slug(profile.company or 'client')}-{platforms}.md"


def _notice(kb_dir: Path, profile: IntegrationProfile) -> list[str]:
    """When the guides were last checked against Capillary's online docs (and a warning if a source page has changed)."""
    lines = source_notice(kb_dir, files_for_profile(profile))
    return ["", *lines] if lines else []


def build_guide(profile: IntegrationProfile, kb_dir: Path, today: date | None = None) -> str:
    """Render the guide. Raises GuideNotReady if any platform's config mode is still unknown."""
    if not profile.platforms or any(p.config_mode is None for p in profile.platforms):
        raise GuideNotReady("Choose whether each app uses Firebase before downloading the guide.")

    today = today or date.today()
    apps = ", ".join(f"{PLATFORM_LABELS[p.platform]} {MODE_LABELS[p.config_mode]}" for p in profile.platforms)
    rows = [
        ("Company", profile.company or "—"),
        ("Apps", apps),
        ("Features", ", ".join(MODULE_LABELS[m] for m in profile.modules) or "—"),
        ("Environment", {"uat": "Testing (UAT)", "production": "Live (Production)"}.get(profile.environment or "", "—")),
        ("Region", REGION_LABELS.get(profile.region or "", "—")),
        ("Customers sign in with", CUSTOMER_ID_LABELS.get(profile.customer_id_type or "", "—")),
    ]

    parts = [
        f"# Hydra SDK integration guide: {profile.company or 'your app'}",
        "",
        f"Generated by the Experience+ Integration Copilot on {today.isoformat()}. "
        "Attach this file to your AI assistant (Claude, Cursor, ChatGPT …) and ask your question; "
        "it contains only the documentation for your setup.",
        *_notice(kb_dir, profile),
        "",
        "## Your setup",
        "",
        "| | |",
        "|---|---|",
        *[f"| {label} | {value} |" for label, value in rows],
        "",
        INSTRUCTIONS,
        "",
        "## Placeholders used in the code",
        "",
        "| Placeholder | Replace with |",
        "|---|---|",
        *[f"| `{name}` | {meaning} |" for name, meaning in PLACEHOLDER_LEGEND],
        "",
        "> This guide is a draft that Capillary engineers are still reviewing. When something "
        "doesn't work as described, check with your Capillary contact.",
        *_key_check_section(profile, kb_dir),
    ]

    for rel in files_for_profile(profile):
        path = kb_dir / rel
        if not path.is_file():
            continue
        content = frontmatter.loads(render_versions(path.read_text(encoding="utf-8"))).content
        parts += ["", "---", "", _demote_headings(content.strip())]

    return "\n".join(parts) + "\n"
