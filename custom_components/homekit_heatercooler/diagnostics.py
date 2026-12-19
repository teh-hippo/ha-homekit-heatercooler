"""Diagnostics for HomeKit HeaterCooler Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DATA_PATCH_STATUS, DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return the routing status and settings of a config entry.

    Entity IDs and fan settings are not secrets, so nothing is redacted.
    """
    domain_data = hass.data.get(DOMAIN, {})
    return {
        "entry": {
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "patch_status": dict(domain_data.get(DATA_PATCH_STATUS, {})),
    }
