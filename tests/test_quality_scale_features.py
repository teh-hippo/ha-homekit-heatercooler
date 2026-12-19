"""Tests for diagnostics, reconfigure, repairs and sensor translations."""

from __future__ import annotations

from custom_components.homekit_heatercooler.const import (
    CONF_FAN_LANE,
    DOMAIN,
    FAN_LANE_MANUAL,
    ISSUE_MISSING_ENTITIES,
)
from custom_components.homekit_heatercooler.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.components.climate import ATTR_HVAC_MODES, HVACMode
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_ENTITIES,
)
from tests.common import ENTITY_ID, MockConfigEntry, set_climate


async def _setup(hass: HomeAssistant, include: list[str]) -> MockConfigEntry:
    set_climate(hass, HVACMode.COOL, **{ATTR_HVAC_MODES: [HVACMode.COOL, HVACMode.OFF]})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_INCLUDE_ENTITIES: include})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_diagnostics_report_settings_and_routing(hass: HomeAssistant) -> None:
    """Diagnostics carry the entry settings and the live routing status."""
    entry = await _setup(hass, [ENTITY_ID])

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["data"][CONF_INCLUDE_ENTITIES] == [ENTITY_ID]
    assert diagnostics["patch_status"]["patched_entities"] == [ENTITY_ID]
    assert diagnostics["patch_status"]["routing_mode"] == "bundled"


async def test_reconfigure_updates_the_entry_and_reloads(hass: HomeAssistant) -> None:
    """Reconfiguring replaces the selection without recreating the entry."""
    entry = await _setup(hass, [ENTITY_ID])

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_INCLUDE_ENTITIES: [ENTITY_ID],
            CONF_EXCLUDE_ENTITIES: ["climate.other"],
            CONF_FAN_LANE: FAN_LANE_MANUAL,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_FAN_LANE] == FAN_LANE_MANUAL
    assert entry.data[CONF_EXCLUDE_ENTITIES] == ["climate.other"]


async def test_repair_issue_tracks_unusable_entities(hass: HomeAssistant) -> None:
    """A selected entity that is not a climate raises a repair, and fixing clears it."""
    registry = ir.async_get(hass)
    entry = await _setup(hass, [ENTITY_ID, "climate.gone"])

    issue = registry.async_get_issue(DOMAIN, ISSUE_MISSING_ENTITIES)
    assert issue is not None
    assert issue.translation_placeholders == {"entities": "climate.gone"}

    hass.config_entries.async_update_entry(
        entry, data={CONF_INCLUDE_ENTITIES: [ENTITY_ID]}
    )
    await hass.async_block_till_done()

    assert registry.async_get_issue(DOMAIN, ISSUE_MISSING_ENTITIES) is None


async def test_sensor_name_comes_from_translations(hass: HomeAssistant) -> None:
    """The diagnostic sensor is named by its translation, not hard-coded."""
    entry = await _setup(hass, [ENTITY_ID])

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_patched_entities"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name.endswith("Patched entities")
    assert er.async_get(hass).async_get(entity_id).translation_key == "patched_entities"
