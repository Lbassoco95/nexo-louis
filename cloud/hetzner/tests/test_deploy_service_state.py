import subprocess
from pathlib import Path

import pytest


HETZNER = Path(__file__).resolve().parents[1]
SYSTEMCTL = """
systemctl() {
  case "$1" in
    is-enabled) [[ "${3}" == "$ENABLED" ]] ;;
    enable|restart|start) echo "$*" ;;
  esac
}
"""


@pytest.mark.parametrize("existing,enabled,expected", [
    ("true", "scheduler", ["restart scheduler"]),
    ("true", "slack-bridge", ["restart slack-bridge"]),
    ("true", "openclaw-gateway", ["restart openclaw-gateway"]),
    ("true", "biblioteca", ["start biblioteca"]),
    ("true", "", []),
    ("false", "", [
        "enable telegram-bridge", "restart telegram-bridge",
        "enable slack-bridge", "restart slack-bridge",
        "enable openclaw-gateway", "restart openclaw-gateway",
        "enable scheduler", "restart scheduler", "enable biblioteca", "start biblioteca",
    ]),
])
def test_deploy_respects_service_enablement(tmp_path, existing, enabled, expected):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("telegram-bridge", "slack-bridge", "openclaw_gateway", "scheduler", "biblioteca"):
        (scripts / f"{name}.py").touch()
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    (credentials / "slack.env").write_text("SLACK_BOT_TOKEN=xoxb-test\n")
    source = (HETZNER / "deploy.sh").read_text()
    helpers = source.split("# ── Helpers", 1)[1].split("# ── Flags", 1)[0].split("\n", 1)[1]
    services = source.split("systemctl daemon-reload\n", 1)[1].split("# Harvester legal SJF", 1)[0]
    script = f"set -euo pipefail\n{SYSTEMCTL}\nEXISTING_OPENCLAW_ENV={existing}\nENABLED={enabled}\nENV_OUT=/dev/null\n"
    output = subprocess.check_output(["bash", "-c", script + helpers + services.replace("/opt/openclaw", str(tmp_path))],
                                     text=True)
    assert [line for line in output.splitlines() if line.startswith(("enable ", "restart ", "start "))] == expected


@pytest.mark.parametrize("existing,enabled,expected", [
    ("true", "", []),
    ("true", "openclaw", ["restart openclaw"]),
    ("false", "", ["enable openclaw", "restart openclaw"]),
])
def test_native_openclaw_install_respects_service_enablement(existing, enabled, expected):
    source = (HETZNER / "openclaw" / "install.sh").read_text()
    service = source.split("systemctl daemon-reload\n", 1)[1].split("# ── 8)", 1)[0]
    script = f"set -euo pipefail\n{SYSTEMCTL}\nEXISTING_OPENCLAW_UNIT={existing}\nENABLED={enabled}\nlog() {{ :; }}\n"
    output = subprocess.check_output(["bash", "-c", script + service], text=True)
    assert output.splitlines() == expected
