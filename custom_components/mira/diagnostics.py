"""Home Assistant's "Download diagnostics" for Mira (docs/spec/diagnostics.md
in the service's repository): the integration's version and settings, Music
Assistant's version, and the service's own file. Home Assistant adds its
version and the custom integrations itself."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant

from . import MiraConfigEntry
from .api import MiraError, MiraNotFound
from .const import MIN_SERVICE, VERSION

_LOGGER = logging.getLogger(__name__)


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: MiraConfigEntry) -> dict[str, Any]:
    """The file. The settings are named, not their values: they may hold
    tokens, addresses, names or a character's text."""
    return {
        "integration": {
            "version": VERSION,
            "min_service": MIN_SERVICE,
            "data": sorted(entry.data),
            "options": sorted(entry.options),
            "state": entry.state.value,
        },
        "music_assistant": _music_assistant(hass),
        "service": await _service(entry),
    }


async def _service(entry: MiraConfigEntry) -> dict[str, Any]:
    """The service's file, or why there is none. The error names no address:
    the file is for an issue."""
    data = getattr(entry, "runtime_data", None)
    if data is None:
        return {"error": "the integration is not loaded"}
    try:
        return await data.client.diagnostics()
    except MiraNotFound:
        return {"error": "the service is older than 0.45.0 and has no diagnostics"}
    except MiraError as err:
        _LOGGER.warning("Mira's diagnostics: the service's part could not be fetched: %s", err)
        return {"error": f"not reachable ({type(err.__cause__ or err).__name__})"}


def _music_assistant(hass: HomeAssistant) -> str | None:
    """Music Assistant's server version, if it is set up; None without it."""
    for ma in hass.config_entries.async_entries("music_assistant"):
        try:
            return str(ma.runtime_data.mass.server_info.server_version)
        except AttributeError:
            return "unknown (not loaded)"
    return None
