"""Enable HomeKit HeaterCooler mapping for selected climate entities."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.dispatcher import dispatcher_send
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_ENTITIES,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .climate_util import normalize_fan_entity_map
from .const import (
    CONF_FAN_ENTITIES,
    CONF_FAN_LANE,
    DATA_PATCH_STATE,
    DATA_PATCH_STATUS,
    DATA_PATCH_STATUS_UNSUB,
    DATA_YAML_EXCLUDE_ENTITIES,
    DATA_YAML_FAN_ENTITIES,
    DATA_YAML_FAN_LANE,
    DATA_YAML_INCLUDE_ENTITIES,
    DEFAULT_FAN_LANE,
    DOMAIN,
    FAN_LANE_AUTO,
    FAN_LANE_MANUAL,
    ISSUE_MISSING_ENTITIES,
    PLATFORMS,
    SIGNAL_PATCH_STATUS_UPDATED,
)
from .patcher import (
    apply_patch,
    native_heatercooler_available,
    remove_patch,
    supports_heatercooler,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Optional(CONF_INCLUDE_ENTITIES, default=[]): vol.All(
                    cv.ensure_list, [cv.entity_id]
                ),
                vol.Optional(CONF_EXCLUDE_ENTITIES, default=[]): vol.All(
                    cv.ensure_list, [cv.entity_id]
                ),
                vol.Optional(CONF_FAN_LANE, default=DEFAULT_FAN_LANE): vol.In(
                    [FAN_LANE_AUTO, FAN_LANE_MANUAL]
                ),
                vol.Optional(CONF_FAN_ENTITIES, default={}): vol.Schema(
                    {cv.entity_id: cv.entity_id}
                ),
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: Mapping[str, Any]) -> bool:
    """Patch HomeKit climate selection and register HeaterCooler accessory."""
    include_entities, exclude_entities = _yaml_entities_from_config(config)
    domain_data = _domain_data(hass)
    domain_data[DATA_YAML_INCLUDE_ENTITIES] = include_entities
    domain_data[DATA_YAML_EXCLUDE_ENTITIES] = exclude_entities
    domain_data[DATA_YAML_FAN_LANE] = _yaml_fan_lane_from_config(config)
    domain_data[DATA_YAML_FAN_ENTITIES] = _yaml_fan_entities_from_config(config)
    _refresh_patch(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HomeKit HeaterCooler from a config entry."""
    entry.async_on_unload(entry.add_update_listener(_async_handle_entry_update))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _refresh_patch(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a HomeKit HeaterCooler config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    _refresh_patch(hass, ignore_entry=entry if unloaded else None)
    return bool(unloaded)


async def _async_handle_entry_update(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle config entry updates."""
    _refresh_patch(hass)


def _yaml_entities_from_config(config: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """Extract include/exclude entity IDs from YAML config."""
    integration_config = config.get(DOMAIN)
    if not isinstance(integration_config, Mapping):
        return set(), set()

    include_entities = _entity_set(integration_config.get(CONF_INCLUDE_ENTITIES))
    exclude_entities = _entity_set(integration_config.get(CONF_EXCLUDE_ENTITIES))
    return include_entities, exclude_entities


def _yaml_fan_lane_from_config(config: Mapping[str, Any]) -> str:
    """Extract the fan lane from YAML config, defaulting to the standard lane."""
    integration_config = config.get(DOMAIN)
    if isinstance(integration_config, Mapping):
        return _valid_fan_lane(integration_config.get(CONF_FAN_LANE))
    return DEFAULT_FAN_LANE


def _valid_fan_lane(value: Any) -> str:
    """Return a recognised fan lane or the default."""
    return value if value in (FAN_LANE_AUTO, FAN_LANE_MANUAL) else DEFAULT_FAN_LANE


def _yaml_fan_entities_from_config(config: Mapping[str, Any]) -> dict[str, str]:
    """Extract the climate-to-fan entity map from YAML config."""
    integration_config = config.get(DOMAIN)
    if isinstance(integration_config, Mapping):
        return normalize_fan_entity_map(integration_config.get(CONF_FAN_ENTITIES))
    return {}


def _entry_entities(entry: ConfigEntry) -> tuple[set[str], set[str]]:
    """Extract include/exclude entity IDs from a config entry."""
    source = entry.options or entry.data
    include_entities = _entity_set(source.get(CONF_INCLUDE_ENTITIES))
    exclude_entities = _entity_set(source.get(CONF_EXCLUDE_ENTITIES))
    return include_entities, exclude_entities


def _entry_fan_entities(entry: ConfigEntry) -> dict[str, str]:
    """Extract the climate-to-fan entity map from a config entry."""
    source = entry.options or entry.data
    return normalize_fan_entity_map(source.get(CONF_FAN_ENTITIES))


def _entity_set(value: Any) -> set[str]:
    """Normalize config values to a set of entity IDs."""
    if not isinstance(value, (list, set, tuple)):
        return set()
    return {item for item in value if isinstance(item, str)}


def _domain_data(hass: HomeAssistant) -> dict[str, Any]:
    """Return mutable domain-scoped storage."""
    existing = hass.data.get(DOMAIN)
    if isinstance(existing, dict):
        return existing
    domain_data: dict[str, Any] = {}
    hass.data[DOMAIN] = domain_data
    return domain_data


def _refresh_patch(
    hass: HomeAssistant, ignore_entry: ConfigEntry | None = None
) -> None:
    """Apply patch with merged YAML and UI-configured entities."""
    domain_data = _domain_data(hass)
    include_entities, exclude_entities = _combined_entities(hass, ignore_entry)
    if include_entities:
        apply_patch(
            hass,
            include_entities,
            exclude_entities,
            _combined_fan_lane(hass, ignore_entry),
            _combined_fan_entities(hass, ignore_entry),
        )
    else:
        remove_patch(hass)
    _register_patch_status_refresh(hass, include_entities, exclude_entities)
    _update_patch_status(hass, include_entities, exclude_entities)
    patch_status = domain_data[DATA_PATCH_STATUS]
    _LOGGER.info(
        "HomeKit HeaterCooler routing loaded (mode=%s, include_entities=%s, "
        "exclude_entities=%s, patched_entities=%s)",
        patch_status["routing_mode"],
        sorted(include_entities),
        sorted(exclude_entities),
        patch_status["patched_entities"],
    )


def _combined_entities(
    hass: HomeAssistant, ignore_entry: ConfigEntry | None = None
) -> tuple[set[str], set[str]]:
    """Collect include/exclude entities from YAML and config entries."""
    domain_data = _domain_data(hass)
    include_entities = _entity_set(domain_data.get(DATA_YAML_INCLUDE_ENTITIES))
    exclude_entities = _entity_set(domain_data.get(DATA_YAML_EXCLUDE_ENTITIES))

    for entry in hass.config_entries.async_entries(DOMAIN):
        if ignore_entry is not None and entry.entry_id == ignore_entry.entry_id:
            continue
        entry_include_entities, entry_exclude_entities = _entry_entities(entry)
        include_entities.update(entry_include_entities)
        exclude_entities.update(entry_exclude_entities)

    return include_entities, exclude_entities


def _combined_fan_lane(
    hass: HomeAssistant, ignore_entry: ConfigEntry | None = None
) -> str:
    """Resolve the bridge-wide fan lane from YAML and config entries."""
    fan_lane = _valid_fan_lane(_domain_data(hass).get(DATA_YAML_FAN_LANE))
    for entry in hass.config_entries.async_entries(DOMAIN):
        if ignore_entry is not None and entry.entry_id == ignore_entry.entry_id:
            continue
        source = entry.options or entry.data
        if CONF_FAN_LANE in source:
            fan_lane = _valid_fan_lane(source.get(CONF_FAN_LANE))
    return fan_lane


def _combined_fan_entities(
    hass: HomeAssistant, ignore_entry: ConfigEntry | None = None
) -> dict[str, str]:
    """Resolve the climate-to-fan entity map from YAML and config entries.

    Unlike the single bridge-wide fan lane, this is a per-climate-entity
    mapping, so entries merge rather than override: a later source only
    replaces the keys it defines.
    """
    fan_entities = dict(
        normalize_fan_entity_map(_domain_data(hass).get(DATA_YAML_FAN_ENTITIES))
    )
    for entry in hass.config_entries.async_entries(DOMAIN):
        if ignore_entry is not None and entry.entry_id == ignore_entry.entry_id:
            continue
        fan_entities.update(_entry_fan_entities(entry))
    return fan_entities


def _register_patch_status_refresh(
    hass: HomeAssistant,
    include_entities: set[str],
    exclude_entities: set[str],
) -> None:
    """Track status-relevant events and refresh diagnostics."""
    domain_data = _domain_data(hass)
    unsubscribe_previous = domain_data.get(DATA_PATCH_STATUS_UNSUB)
    if callable(unsubscribe_previous):
        unsubscribe_previous()

    target_entities = sorted(include_entities - exclude_entities)

    @callback
    def _handle_status_refresh(_event: Any = None) -> None:
        current_include_entities, current_exclude_entities = _combined_entities(hass)
        _update_patch_status(hass, current_include_entities, current_exclude_entities)

    unsubscribe_state: Callable[[], None] | None = None
    if target_entities:
        unsubscribe_state = async_track_state_change_event(
            hass,
            target_entities,
            _handle_status_refresh,
        )

    unsubscribe_started: Callable[[], None] | None = None
    if hass.state is not CoreState.running:
        unsubscribe_started = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED,
            _handle_status_refresh,
        )

    def _unsubscribe() -> None:
        if unsubscribe_state:
            unsubscribe_state()
        if unsubscribe_started:
            unsubscribe_started()

    domain_data[DATA_PATCH_STATUS_UNSUB] = _unsubscribe


def _update_patch_status(
    hass: HomeAssistant,
    include_entities: set[str],
    exclude_entities: set[str],
) -> None:
    """Recompute and publish patch diagnostics."""
    domain_data = _domain_data(hass)
    status = _build_patch_status(hass, include_entities, exclude_entities)
    domain_data[DATA_PATCH_STATUS] = status
    _sync_missing_entities_issue(hass, status)
    dispatcher_send(hass, SIGNAL_PATCH_STATUS_UPDATED)


def _sync_missing_entities_issue(hass: HomeAssistant, status: dict[str, Any]) -> None:
    """Raise a repair for selected entities that are not climates, else clear it.

    Waits for startup: entities of slow integrations legitimately appear late,
    and a repair for those would only be noise.
    """
    unusable = sorted([*status["missing_entities"], *status["non_climate_entities"]])
    if unusable and hass.state is CoreState.running:
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_MISSING_ENTITIES,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_MISSING_ENTITIES,
            translation_placeholders={"entities": ", ".join(unusable)},
        )
    elif not unusable:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_MISSING_ENTITIES)


def _build_patch_status(
    hass: HomeAssistant,
    include_entities: set[str],
    exclude_entities: set[str],
) -> dict[str, Any]:
    """Collect patch status details for diagnostic entities."""
    patch_state = _domain_data(hass).get(DATA_PATCH_STATE)
    fan_entities = patch_state.fan_entities if patch_state else {}
    target_entities = sorted(include_entities - exclude_entities)
    patched_entities: list[str] = []
    missing_entities: list[str] = []
    unsupported_entities: list[str] = []
    non_climate_entities: list[str] = []

    for entity_id in target_entities:
        state = hass.states.get(entity_id)
        if state is None:
            missing_entities.append(entity_id)
            continue
        if state.domain != "climate":
            non_climate_entities.append(entity_id)
            continue
        if supports_heatercooler(state, fan_entities.get(entity_id)):
            patched_entities.append(entity_id)
            continue
        unsupported_entities.append(entity_id)

    hook_installed = bool(patch_state)

    return {
        "patch_active": hook_installed and bool(patched_entities),
        "hook_installed": hook_installed,
        "native_support": native_heatercooler_available(),
        # Describes what routing is actually in effect, not what we intended.
        # apply_patch declines to install on a HomeKit signature change.
        "routing_mode": "bundled" if hook_installed else "inactive",
        "include_entities": sorted(include_entities),
        "exclude_entities": sorted(exclude_entities),
        "target_entities": target_entities,
        "patched_entities": patched_entities,
        "patched_entities_count": len(patched_entities),
        "missing_entities": missing_entities,
        "unsupported_entities": unsupported_entities,
        "non_climate_entities": non_climate_entities,
        "last_refresh": dt_util.utcnow().isoformat(),
    }
