"""The quality scale file must stay complete and honest."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent / "custom_components" / "homekit_heatercooler"
RULES = {
    "bronze": """action-setup appropriate-polling brands common-modules
        config-flow-test-coverage config-flow dependency-transparency docs-actions
        docs-high-level-description docs-installation-instructions
        docs-removal-instructions entity-event-setup entity-unique-id
        has-entity-name runtime-data test-before-configure test-before-setup
        unique-config-entry""",
    "silver": """action-exceptions config-entry-unloading docs-configuration-parameters
        docs-installation-parameters entity-unavailable integration-owner
        log-when-unavailable parallel-updates reauthentication-flow test-coverage""",
    "gold": """devices diagnostics discovery-update-info discovery docs-data-update
        docs-examples docs-known-limitations docs-supported-devices
        docs-supported-functions docs-troubleshooting docs-use-cases
        dynamic-devices entity-category entity-device-class
        entity-disabled-by-default entity-translations exception-translations
        icon-translations reconfiguration-flow repair-issues stale-devices""",
    "platinum": "async-dependency inject-websession strict-typing",
}


def _rules() -> dict[str, object]:
    return yaml.safe_load((ROOT / "quality_scale.yaml").read_text())["rules"]


def test_every_rule_has_a_status() -> None:
    expected = {rule for tier in RULES.values() for rule in tier.split()}
    assert set(_rules()) == expected


def test_no_rule_is_left_todo_and_exemptions_say_why() -> None:
    for name, value in _rules().items():
        if value == "done":
            continue
        assert isinstance(value, dict), name
        assert value["status"] in ("done", "exempt"), name
        if value["status"] == "exempt":
            assert value.get("comment"), f"{name} is exempt without a reason"
