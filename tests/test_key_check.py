"""The kit carries a script that tests the Capillary values on the developer's own machine. These tests run the script that the real kit
contains, offline for the form checks; the live checks against Capillary's endpoints run with RUN_LIVE=1."""

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import ROOT
from app.graph.state import IntegrationProfile
from app.kb.guide import _required_values, build_guide
from app.sync.clusters import load_reference

KB = ROOT / "knowledge_base"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")
GOOD_KEY = "A" * 43 + "="


def profile(platforms, modules=("core",), region="NA"):
    return IntegrationProfile.model_validate(
        {"company": "T", "platforms": platforms, "modules": list(modules), "environment": "uat", "region": region, "customer_id_type": "mobile", "confirmed": True}
    )


def script_from_kit(p: IntegrationProfile) -> str:
    kit = build_guide(p, KB)
    section = kit.split("## Check your Capillary values before you start", 1)[1]
    return re.search(r"```bash\n(.*?)\n```", section, re.DOTALL).group(1) + "\n"


def run(script: str, tmp_path: Path, values: dict, offline=True, cwd: Path | None = None):
    for name, value in values.items():
        script = re.sub(rf"(?m)^{name}=''", lambda _m, n=name, v=value: f"{n}='{v}'", script, count=1)
    path = tmp_path / "check-hydra-values.sh"
    path.write_text(script)
    env = {**os.environ, **({"HYDRA_CHECK_OFFLINE": "1"} if offline else {})}
    done = subprocess.run([BASH, str(path)], capture_output=True, text=True, cwd=cwd or tmp_path, env=env, timeout=120, check=False)
    return done.returncode, done.stdout


ANDROID_WEB = profile([{"platform": "android", "config_mode": "firebase"}, {"platform": "web", "config_mode": "direct"}], ["core", "push", "gamification"])
ALL_GOOD = {
    "ACCOUNT_ID": "acc-12345", "BASE_URL": "https://mapp-uscrm.api.capillarytech.com/", "SSL_PUBLIC_KEY": GOOD_KEY, "ORG_ID": "100458",
    "GAMIFICATION_KEY": "supersecretwritekey", "GAMIFICATION_REGION": "us", "GAMIFICATION_BASE_URL": "https://gamification.example.test",
    "APPLICATION_ID": "com.example.app", "APP_SHA256": ":".join(["AB"] * 32), "BUNDLE_ID": "com.example.app",
}


def test_the_required_values_follow_the_setup():
    android = _required_values(profile([{"platform": "android", "config_mode": "firebase"}]))
    assert android == ["ACCOUNT_ID", "BASE_URL", "SSL_PUBLIC_KEY", "APPLICATION_ID", "APP_SHA256"]  # no org id, no bundle id, no web
    web = _required_values(profile([{"platform": "web", "config_mode": "direct"}], ["core", "gamification"]))
    assert "SSL_PUBLIC_KEY" not in web and {"ORG_ID", "GAMIFICATION_KEY", "GAMIFICATION_REGION", "GAMIFICATION_BASE_URL"} <= set(web)
    assert "APPLICATION_ID" not in web and "BUNDLE_ID" not in web
    ios = _required_values(profile([{"platform": "ios", "config_mode": "direct"}]))
    assert "ORG_ID" in ios and "BUNDLE_ID" in ios and "APPLICATION_ID" not in ios  # direct mode passes the org id
    flutter = _required_values(profile([{"platform": "flutter", "config_mode": "firebase"}]))
    assert {"APPLICATION_ID", "BUNDLE_ID", "SSL_PUBLIC_KEY"} <= set(flutter) and "APP_SHA256" not in flutter


def test_the_kit_has_the_section_filled_in_for_the_client_and_never_a_real_key():
    kit = build_guide(ANDROID_WEB, KB)
    assert "## Check your Capillary values before you start" in kit and "bash check-hydra-values.sh" in kit
    assert 'EXPECTED_HOST="mapp-uscrm.api.capillarytech.com"' in kit and "mapp-incrm.api.capillarytech.com" in kit.split("KNOWN_HOSTS=")[1].split("\n")[0]
    assert re.search(r'REQUIRED="ACCOUNT_ID BASE_URL SSL_PUBLIC_KEY ORG_ID ', kit) and "__REQUIRED__" not in kit and "__KNOWN_HOSTS__" not in kit
    assert "Before writing any code, have the developer run the check" in kit
    assert not any(re.search(r"[A-Za-z0-9+/]{43}=", line) for line in kit.splitlines())  # we put no SSL key in a kit


def test_good_values_pass_and_secrets_are_not_printed(tmp_path):
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, ALL_GOOD)
    assert code == 0, out
    assert "supersecretwritekey" not in out and "PASS  GAMIFICATION_REGION" in out and "INFO  GAMIFICATION_KEY" in out and "INFO  ACCOUNT_ID" in out
    assert "PASS  BASE_URL" in out and "format is fine, but it was not compared" in out  # offline: the key is not compared


def test_a_missing_required_value_and_skipped_optional_ones(tmp_path):
    code, out = run(script_from_kit(profile([{"platform": "android", "config_mode": "firebase"}])), tmp_path, {"BASE_URL": "https://mapp-incrm.api.capillarytech.com/", "ACCOUNT_ID": "a1"})
    assert code == 1 and "FAIL  SSL_PUBLIC_KEY" in out and "missing" in out and "FAIL  APPLICATION_ID" in out and "FAIL  APP_SHA256" in out
    assert "SKIP  ORG_ID" in out and "SKIP  BUNDLE_ID" in out  # not needed for this setup


@pytest.mark.parametrize(
    ("name", "value", "expect"),
    [
        ("ACCOUNT_ID", "YOUR_ACCOUNT_ID", "placeholder"),
        ("ACCOUNT_ID", "{{account_id}}", "placeholder"),
        ("ACCOUNT_ID", "has space", "space"),
        ("BASE_URL", "http://mapp-incrm.api.capillarytech.com/", "https://"),
        ("BASE_URL", "https://example.com/", "not one of Capillary's cluster endpoints"),
        ("SSL_PUBLIC_KEY", "short", "44-character"),
        ("ORG_ID", "abc", "not all digits"),
        ("GAMIFICATION_REGION", "EU", "must be IN, US or ME"),
        ("GAMIFICATION_BASE_URL", "http://x.example", "https://"),
        ("APPLICATION_ID", "notanid", "not a valid application ID"),
        ("APP_SHA256", "AB:CD", "not a SHA-256"),
        ("BUNDLE_ID", "x", "not a valid bundle ID"),
    ],
)
def test_each_kind_of_mistake_is_caught(tmp_path, name, value, expect):
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, {**ALL_GOOD, name: value})
    assert expect in out, out
    assert code == (0 if name == "ORG_ID" else 1)  # an Org Id that isn't digits is a warning, the rest are failures


def test_a_different_cluster_than_the_one_chosen_is_a_warning(tmp_path):
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, {**ALL_GOOD, "BASE_URL": "https://mapp-eucrm.api.capillarytech.com/"})
    assert code == 0 and "WARN  BASE_URL" in out and "not the cluster you chose" in out


def test_the_application_id_and_bundle_id_are_matched_with_the_firebase_files(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "google-services.json").write_text('{"client": [{"client_info": {"android_client_info": {"package_name": "com.example.other"}}}]}')
    (tmp_path / "GoogleService-Info.plist").write_text("<dict><key>BUNDLE_ID</key>\n<string>com.example.app</string></dict>")
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, ALL_GOOD)
    assert code == 1 and "FAIL  APPLICATION_ID" in out and "package_name in ./app/google-services.json" in out
    assert "matches BUNDLE_ID in ./GoogleService-Info.plist" in out
    (tmp_path / "app" / "google-services.json").write_text('{"x": {"package_name": "com.example.app"}}')
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, ALL_GOOD)
    assert code == 0 and "matches package_name in ./app/google-services.json" in out


# ── against Capillary's real endpoints (needs the network): RUN_LIVE=1 uv run pytest tests/test_key_check.py ──────────────────────────

live = pytest.mark.skipif(not os.environ.get("RUN_LIVE") or not shutil.which("openssl") or not shutil.which("curl"), reason="set RUN_LIVE=1 (needs network, openssl, curl)")


@live
@pytest.mark.parametrize("cluster_id", ["IN_APAC", "SEA", "EU", "SG_APAC2", "NA"])
def test_live_the_ssl_key_check_against_each_cluster(tmp_path, cluster_id):
    _, clusters = load_reference(KB)
    cluster = next(c for c in clusters if c.id == cluster_id)
    only = {"BASE_URL": cluster.base_url, "ACCOUNT_ID": "acc1", "SSL_PUBLIC_KEY": GOOD_KEY, "APPLICATION_ID": "com.example.app", "APP_SHA256": "AB" * 32}
    script = script_from_kit(profile([{"platform": "android", "config_mode": "firebase"}], region=cluster_id))
    code, out = run(script, tmp_path, only, offline=False)
    assert code == 1 and "FAIL  SSL_PUBLIC_KEY" in out and "does NOT match" in out, out  # a wrong key is caught
    live_pin = re.search(r"live key: ([A-Za-z0-9+/]{43}=)", out).group(1)
    assert hashlib.sha256(live_pin.encode()).hexdigest() == cluster.ssl_key_sha256  # the endpoint serves the key Confluence lists
    assert "PASS  BASE_URL" in out and "answers over HTTPS" in out
    code, out = run(script, tmp_path, {**only, "SSL_PUBLIC_KEY": live_pin}, offline=False)
    assert code == 0 and "PASS  SSL_PUBLIC_KEY" in out and "serves right now" in out, out  # the right key passes


@live
def test_live_an_unreachable_endpoint_is_reported(tmp_path):
    code, out = run(script_from_kit(ANDROID_WEB), tmp_path, {**ALL_GOOD, "GAMIFICATION_BASE_URL": "https://gamification.invalid/"}, offline=False)
    assert code == 1 and "FAIL  GAMIFICATION_BASE_URL" in out and "unreachable" in out, out


def test_values_are_read_exactly_as_pasted_dollar_signs_are_not_expanded(tmp_path):
    script = script_from_kit(ANDROID_WEB)
    assert "ACCOUNT_ID=''" in script and 'ACCOUNT_ID=""' not in script  # single quotes: no expansion
    code, out = run(script, tmp_path, {**ALL_GOOD, "ACCOUNT_ID": "ab$HOME`id`x"})
    assert "FAIL  ACCOUNT_ID" in out and "quote character" in out  # a backtick is still caught, and nothing was run
    code, out = run(script, tmp_path, {**ALL_GOOD, "ACCOUNT_ID": "ab$HOME"})
    assert code == 0 and "set (7 characters)" in out  # 7 = the literal text, not the expanded home directory


def test_without_curl_or_openssl_the_network_checks_are_skipped_with_a_warning(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("sed", "tr", "grep", "find", "head", "mktemp", "rm", "cat"):  # everything the script needs except curl and openssl
        (tools / name).symlink_to(shutil.which(name))
    script = script_from_kit(ANDROID_WEB)
    for name, value in ALL_GOOD.items():
        script = re.sub(rf"(?m)^{name}=''", lambda _m, n=name, v=value: f"{n}='{v}'", script, count=1)
    path = tmp_path / "check.sh"
    path.write_text(script)
    done = subprocess.run([BASH, str(path)], capture_output=True, text=True, cwd=tmp_path, env={"PATH": str(tools)}, timeout=60, check=False)
    assert "WARN  SETUP" in done.stdout and "curl or openssl was not found" in done.stdout, done.stdout + done.stderr
    assert "PASS  BASE_URL" in done.stdout and "format is fine, but it was not compared" in done.stdout and done.returncode == 0
