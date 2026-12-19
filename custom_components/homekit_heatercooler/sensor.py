"""Diagnostic sensors for HomeKit HeaterCooler Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DATA_PATCH_STATUS, DOMAIN, SIGNAL_PATCH_STATUS_UPDATED

# The sensor is push-updated from a dispatcher signal and never polls.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up diagnostic entities for a config entry."""
    async_add_entities([HomeKitHeaterCoolerPatchedEntitiesSensor(entry)])


class HomeKitHeaterCoolerPatchedEntitiesSensor(SensorEntity):
    """Show how many selected entities are currently patched."""

    _attr_has_entity_name = True
    _attr_translation_key = "patched_entities"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the diagnostic sensor."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_patched_entities"

    @property
    def native_value(self) -> int:
        """Return number of entities currently eligible for HeaterCooler patching."""
        return int(self._patch_status.get("patched_entities_count", 0))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return patch diagnostics.

        Passed straight through from the shared status, so a new diagnostic
        needs adding in one place only and no key can silently fall back to a
        default that contradicts what is actually in effect.
        """
        return {
            key: value
            for key, value in self._patch_status.items()
            if key != "patched_entities_count"
        }

    @property
    def device_info(self) -> DeviceInfo:
        """Return integration device metadata for UI grouping."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name="HomeKit HeaterCooler Bridge",
            manufacturer="Home Assistant",
            model="HeaterCooler routing",
            configuration_url="https://github.com/teh-hippo/ha-homekit-heatercooler",
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to runtime patch updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PATCH_STATUS_UPDATED,
                self._handle_patch_status_update,
            )
        )

    @callback
    def _handle_patch_status_update(self) -> None:
        """Write updated patch status to Home Assistant state."""
        self.async_write_ha_state()

    @property
    def _patch_status(self) -> dict[str, Any]:
        """Return current patch diagnostics from shared domain data."""
        hass = getattr(self, "hass", None)
        if hass is None:
            return {}
        domain_data = hass.data.get(DOMAIN)
        if not isinstance(domain_data, dict):
            return {}
        status = domain_data.get(DATA_PATCH_STATUS)
        if not isinstance(status, dict):
            return {}
        return status
