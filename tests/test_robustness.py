"""Tests for the defensive and edge paths of the integration."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from custom_components.homekit_heatercooler.climate_util import (
    HEAT_COOL_DEADBAND,
    get_fan_modes_and_speeds,
    get_temperature_range_from_state,
    resolve_target_temp_range,
)
from custom_components.homekit_heatercooler.const import (
    CONF_FAN_ENTITIES,
    CONF_FAN_ENTITY_ID,
    CONF_FAN_LANE,
    DATA_PATCH_STATE,
    DATA_PATCH_STATUS,
    DOMAIN,
    FAN_LANE_MANUAL,
)
from custom_components.homekit_heatercooler.patcher import remove_patch
from custom_components.homekit_heatercooler.sensor import (
    HomeKitHeaterCoolerPatchedEntitiesSensor,
)
from custom_components.homekit_heatercooler.type_heatercooler import (
    CHAR_COOLING_THRESHOLD_TEMPERATURE,
    CHAR_HEATING_THRESHOLD_TEMPERATURE,
    CHAR_ROTATION_SPEED,
    HC_COOLING,
    HC_HEATING,
    HC_IDLE,
    HeaterCooler,
)
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_FAN_MODES,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODES,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    ATTR_TEMPERATURE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_SUPPORTED_FEATURES, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_ENTITIES,
)
from homeassistant.setup import async_setup_component
from tests.common import ENTITY_ID, MockConfigEntry, async_mock_service, set_climate

COOL_OFF = {ATTR_HVAC_MODES: [HVACMode.COOL, HVACMode.OFF]}
RANGE = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
SINGLE = ClimateEntityFeature.TARGET_TEMPERATURE


def _accessory(
    hass: HomeAssistant, hk_driver: object, config: dict | None = None
) -> HeaterCooler:
    return HeaterCooler(hass, hk_driver, "Test", ENTITY_ID, 2, config or {})


# --- helpers -----------------------------------------------------------------


def test_unconfigured_fan_lane_still_orders_predefined_speeds() -> None:
    _, ordered = get_fan_modes_and_speeds({ATTR_FAN_MODES: ["High", "Low"]})
    assert ordered == ["low", "high"]


def test_inverted_bounds_survive_rounding() -> None:
    state = State("climate.x", "cool", {ATTR_MIN_TEMP: 16.04, ATTR_MAX_TEMP: 16.06})
    low, high = get_temperature_range_from_state(state, "°C", 7, 35)
    assert low <= high


def test_range_write_that_pins_the_lower_bound_keeps_the_deadband() -> None:
    high, low = resolve_target_temp_range(25, 20, 18, None, 17, 30)
    assert high - low >= HEAT_COOL_DEADBAND or high == 30
    assert low >= 17


def test_raising_the_low_threshold_inside_the_range_leaves_high_alone() -> None:
    assert resolve_target_temp_range(25, 20, None, 22, 10, 30) == (25, 22)


# --- patch and sensor guards -------------------------------------------------


async def test_remove_patch_tolerates_foreign_domain_data(hass: HomeAssistant) -> None:
    hass.data[DOMAIN] = "not a dict"
    remove_patch(hass)
    assert hass.data[DOMAIN] == "not a dict"


async def test_sensor_ignores_missing_or_malformed_status(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    sensor = HomeKitHeaterCoolerPatchedEntitiesSensor(entry)
    assert sensor.native_value == 0  # not added to hass yet

    sensor.hass = hass
    assert sensor.native_value == 0  # no domain data
    hass.data[DOMAIN] = {DATA_PATCH_STATUS: "bad"}
    assert sensor.native_value == 0  # malformed status


# --- YAML, startup and multiple sources --------------------------------------


async def test_yaml_configuration_is_merged_with_entries(hass: HomeAssistant) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_INCLUDE_ENTITIES: [ENTITY_ID],
                CONF_EXCLUDE_ENTITIES: ["climate.skipped"],
                CONF_FAN_LANE: FAN_LANE_MANUAL,
                CONF_FAN_ENTITIES: {ENTITY_ID: "fan.test"},
            }
        },
    )
    await hass.async_block_till_done()

    status = hass.data[DOMAIN][DATA_PATCH_STATUS]
    assert status["include_entities"] == [ENTITY_ID]
    assert status["exclude_entities"] == ["climate.skipped"]
    assert hass.data[DOMAIN][DATA_PATCH_STATE].fan_lane == FAN_LANE_MANUAL
    assert hass.data[DOMAIN][DATA_PATCH_STATE].fan_entities == {ENTITY_ID: "fan.test"}


async def test_unloading_one_entry_keeps_the_other_entries_settings(
    hass: HomeAssistant,
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    first = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_INCLUDE_ENTITIES: [ENTITY_ID], CONF_FAN_LANE: FAN_LANE_MANUAL},
    )
    second = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_INCLUDE_ENTITIES: ["climate.other"],
            CONF_FAN_ENTITIES: {"climate.other": "fan.other"},
        },
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()

    state = hass.data[DOMAIN][DATA_PATCH_STATE]
    assert state.include_entities == {ENTITY_ID}
    assert state.fan_lane == FAN_LANE_MANUAL
    assert state.fan_entities == {}


async def test_status_follows_target_entity_state_changes(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_INCLUDE_ENTITIES: [ENTITY_ID]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][DATA_PATCH_STATUS]["missing_entities"] == [ENTITY_ID]

    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][DATA_PATCH_STATUS]["missing_entities"] == []


async def test_repair_waits_for_startup_then_reports(hass: HomeAssistant) -> None:
    """Entities of slow integrations are not reported before Home Assistant runs."""
    hass.set_state(CoreState.not_running)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_INCLUDE_ENTITIES: [ENTITY_ID]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "missing_entities") is None

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, "missing_entities") is not None

    # Re-registering the refresh drops the one-shot startup listener cleanly.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


# --- service failures --------------------------------------------------------


async def test_unexpected_service_error_resyncs_the_accessory(
    hass: HomeAssistant, hk_driver: object, caplog: pytest.LogCaptureFixture
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    accessory = _accessory(hass, hk_driver)

    async def boom(call: object) -> None:
        raise RuntimeError("integration crashed")

    hass.services.async_register(CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, boom)
    with caplog.at_level(logging.ERROR):
        accessory._set_chars({"Active": 0})
        await hass.async_block_till_done()

    assert "raised unexpectedly" in caplog.text
    assert accessory.char_active.value == 1


async def test_resync_survives_a_missing_state_and_a_failing_update(
    hass: HomeAssistant, hk_driver: object, caplog: pytest.LogCaptureFixture
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    accessory = _accessory(hass, hk_driver)

    async def failing(call: object) -> None:
        raise RuntimeError("integration crashed")

    hass.services.async_register(CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, failing)

    hass.states.async_remove(ENTITY_ID)
    assert not await accessory.async_call_service_and_wait(
        CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, {"entity_id": ENTITY_ID}
    )

    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    with (
        patch.object(accessory, "async_update_state", side_effect=ValueError("bad")),
        caplog.at_level(logging.ERROR),
    ):
        assert not await accessory.async_call_service_and_wait(
            CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, {"entity_id": ENTITY_ID}
        )
    assert "re-syncing HomeKit state failed" in caplog.text


# --- fan helpers -------------------------------------------------------------


async def test_fan_helpers_without_a_linked_fan(
    hass: HomeAssistant, hk_driver: object
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF, **{ATTR_FAN_MODES: []})
    accessory = _accessory(hass, hk_driver)

    assert accessory.fan_percentage_step == 1.0
    accessory._sync_fan_entity_speed()
    assert accessory._fan_speed_params(50) is None  # no slider
    assert accessory._fan_entity_speed_params(50) is None  # no linked fan


async def test_linked_fan_without_state_or_percentage(
    hass: HomeAssistant, hk_driver: object
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    accessory = _accessory(hass, hk_driver, {CONF_FAN_ENTITY_ID: "fan.test"})
    assert accessory.fan_percentage_step == 1.0
    accessory._sync_fan_entity_speed()  # fan has no state yet

    hass.states.async_set("fan.test", "on", {})
    accessory._sync_fan_entity_speed()  # fan reports no percentage


async def test_out_of_range_speed_writes_are_ignored(
    hass: HomeAssistant, hk_driver: object
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    accessory = _accessory(hass, hk_driver)
    assert accessory._fan_speed_params(0) is None

    linked = _accessory(hass, hk_driver, {CONF_FAN_ENTITY_ID: "fan.test"})
    # HomeKit clamps an out-of-range write to the slider's own limit.
    assert linked._fan_entity_speed_params(150) == (
        "set_percentage",
        {"percentage": 100.0},
    )
    assert linked._fan_entity_speed_params("fast") is None

    calls = async_mock_service(hass, "fan", "set_percentage")
    linked._set_chars({CHAR_ROTATION_SPEED: "fast"})
    await hass.async_block_till_done()
    assert not calls


# --- temperature and action derivation ---------------------------------------


async def test_single_setpoint_in_a_range_mode_follows_the_nearer_threshold(
    hass: HomeAssistant, hk_driver: object
) -> None:
    """A range-mode entity with one setpoint takes the threshold that moved."""
    set_climate(
        hass,
        HVACMode.HEAT_COOL,
        **{
            ATTR_SUPPORTED_FEATURES: SINGLE,
            ATTR_HVAC_MODES: [HVACMode.HEAT_COOL, HVACMode.OFF],
            ATTR_TEMPERATURE: 22,
        },
    )
    accessory = _accessory(hass, hk_driver)
    calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)

    accessory._set_chars(
        {
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 26,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 21,
        }
    )
    await hass.async_block_till_done()
    assert calls
    assert calls[-1].data[ATTR_TEMPERATURE] in (21, 26)

    hass.states.async_set(
        ENTITY_ID,
        HVACMode.HEAT_COOL,
        {**hass.states.get(ENTITY_ID).attributes, ATTR_TEMPERATURE: None},
    )
    accessory._set_chars(
        {
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 27,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 20,
        }
    )
    await hass.async_block_till_done()
    assert calls[-1].data[ATTR_TEMPERATURE] == 20


async def test_threshold_write_without_a_state_is_dropped(
    hass: HomeAssistant, hk_driver: object
) -> None:
    set_climate(hass, HVACMode.COOL, **COOL_OFF)
    accessory = _accessory(hass, hk_driver)
    calls = async_mock_service(hass, CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)
    hass.states.async_remove(ENTITY_ID)

    accessory._set_chars({CHAR_COOLING_THRESHOLD_TEMPERATURE: 25})
    await hass.async_block_till_done()
    assert not calls


async def test_single_threshold_entity_ignores_range_attributes_it_cannot_show(
    hass: HomeAssistant, hk_driver: object
) -> None:
    for modes in ([HVACMode.COOL, HVACMode.OFF], [HVACMode.HEAT, HVACMode.OFF]):
        set_climate(
            hass,
            modes[0],
            **{
                ATTR_HVAC_MODES: modes,
                ATTR_TARGET_TEMP_HIGH: 26,
                ATTR_TARGET_TEMP_LOW: 20,
            },
        )
        accessory = _accessory(hass, hk_driver)
        assert accessory.char_active.value == 1


async def test_derived_action_for_range_and_unrelated_modes(
    hass: HomeAssistant, hk_driver: object
) -> None:
    base = {
        ATTR_SUPPORTED_FEATURES: RANGE,
        ATTR_HVAC_MODES: [HVACMode.HEAT_COOL, HVACMode.FAN_ONLY, HVACMode.OFF],
        ATTR_TARGET_TEMP_HIGH: 24,
        ATTR_TARGET_TEMP_LOW: 20,
    }
    # Above the cooling threshold: cooling. Below the heating one: heating.
    set_climate(hass, HVACMode.HEAT_COOL, **base, **{ATTR_CURRENT_TEMPERATURE: 27})
    assert _accessory(hass, hk_driver).char_current_state.value == HC_COOLING
    set_climate(hass, HVACMode.HEAT_COOL, **base, **{ATTR_CURRENT_TEMPERATURE: 17})
    assert _accessory(hass, hk_driver).char_current_state.value == HC_HEATING

    # No range reported: both thresholds fall back to the single setpoint.
    set_climate(
        hass,
        HVACMode.HEAT_COOL,
        **{
            ATTR_SUPPORTED_FEATURES: SINGLE,
            ATTR_HVAC_MODES: [HVACMode.HEAT_COOL, HVACMode.OFF],
            ATTR_TEMPERATURE: 22,
            ATTR_CURRENT_TEMPERATURE: 26,
        },
    )
    assert _accessory(hass, hk_driver).char_current_state.value == HC_COOLING

    # A mode with no heating or cooling meaning is idle.
    set_climate(
        hass,
        HVACMode.FAN_ONLY,
        **{ATTR_HVAC_MODES: [HVACMode.FAN_ONLY, HVACMode.OFF]},
    )
    assert _accessory(hass, hk_driver).char_current_state.value == HC_IDLE
    assert ATTR_HVAC_ACTION not in hass.states.get(ENTITY_ID).attributes
