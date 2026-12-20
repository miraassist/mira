"""switch.mira_quiet_mode: no announcements while on; and one quiet mode per
room (mira-app docs/spec/room-quiet.md): a switch per room, in its area, and
the entity action mira.set_quiet for several at once."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MiraConfigEntry
from .api import MiraError
from .const import DOMAIN, ROOM_QUIET_SERVICE
from .coordinator import MiraCoordinator
from .entity import MiraEntity
from .managed import room_satellites
from .signing import for_context

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_QUIET = "set_quiet"
# The room switch's area was set once, when it was made (decision 3): kept in
# its entity registry options, so a switch the user moved stays where it is.
OPTION_AREA_SET = "area_set"


async def async_setup_entry(
    hass: HomeAssistant, entry: MiraConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities([QuietModeSwitch(coordinator, "quiet_mode")])
    # mira.set_quiet: Home Assistant resolves its target (entities, areas,
    # floors, labels) to this platform's switches only (decision 4).
    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_SET_QUIET, {vol.Required("quiet"): cv.boolean}, "async_set_quiet"
    )
    rooms: dict[str, RoomQuietSwitch] = {}
    warned: list[bool] = [False]

    @callback
    def sync_rooms() -> None:
        """One switch per room the integration knows, while the service
        knows quiet rooms; a room that is gone takes its switch along."""
        if coordinator.service_below(ROOM_QUIET_SERVICE):
            if not warned[0]:
                warned[0] = True
                _LOGGER.warning(
                    "The Mira service %s has no quiet mode per room; it needs version %s: no room switches",
                    coordinator.service_version,
                    ROOM_QUIET_SERVICE,
                )
            return
        areas = set(room_satellites(hass))
        new = [RoomQuietSwitch(coordinator, area) for area in sorted(areas - rooms.keys())]
        for switch in new:
            rooms[switch.area] = switch
        if new:
            async_add_entities(new)
        registry = er.async_get(hass)
        for area in sorted(rooms.keys() - areas):
            switch = rooms.pop(area)
            if switch.entity_id and registry.async_get(switch.entity_id):
                _LOGGER.info("Room %s has no satellite any more: its quiet mode switch goes", area)
                registry.async_remove(switch.entity_id)

    sync_rooms()
    entry.async_on_unload(coordinator.async_add_listener(sync_rooms))


class QuietModeSwitch(MiraEntity, SwitchEntity):
    """The service's quiet mode."""

    _attr_icon = "mdi:volume-off"

    @property
    def is_on(self) -> bool | None:
        return (self.coordinator.data or {}).get("quiet_mode")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def async_set_quiet(self, quiet: bool) -> None:
        await self._set(quiet)

    async def _set(self, enabled: bool) -> None:
        try:
            await self.coordinator.client.set_quiet_mode(enabled, on_behalf=for_context(self._context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira did not accept quiet mode: {err}") from err
        self.coordinator.async_set_updated_data({**(self.coordinator.data or {}), "quiet_mode": enabled})


class RoomQuietSwitch(MiraEntity, SwitchEntity):
    """A room's own quiet mode; which room it silences is the room it was
    made for (its unique id), wherever the user moves it."""

    _attr_icon = "mdi:bed"

    def __init__(self, coordinator: MiraCoordinator, area: str) -> None:
        super().__init__(coordinator, "room_quiet_mode")
        self.area = area
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_quiet_mode_{area}"
        place = ar.async_get(coordinator.hass).async_get_area(area)
        self._attr_translation_placeholders = {"room": place.name if place else area}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._put_in_area()

    @callback
    def _put_in_area(self) -> None:
        """Into the room's area by its id, once (decision 3)."""
        registry = er.async_get(self.hass)
        entry = registry.async_get(self.entity_id)
        if entry is None or (entry.options.get(DOMAIN) or {}).get(OPTION_AREA_SET):
            return
        try:
            if ar.async_get(self.hass).async_get_area(self.area) is None:
                raise ValueError(f"no area {self.area!r}")
            registry.async_update_entity(self.entity_id, area_id=self.area)
            registry.async_update_entity_options(self.entity_id, DOMAIN, {OPTION_AREA_SET: True})
        except (ValueError, KeyError) as err:
            _LOGGER.warning(
                "Could not put %s into its room's area (%s); it works by its entity id", self.entity_id, err
            )

    @property
    def is_on(self) -> bool | None:
        return self.area in ((self.coordinator.data or {}).get("quiet_rooms") or [])

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def async_set_quiet(self, quiet: bool) -> None:
        await self._set(quiet)

    async def _set(self, enabled: bool) -> None:
        if self.coordinator.service_below(ROOM_QUIET_SERVICE):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="room_quiet_needs_update",
                translation_placeholders={"minimum": ROOM_QUIET_SERVICE, "service": self.coordinator.service_version},
            )
        try:
            await self.coordinator.client.set_room_quiet_mode(self.area, enabled, on_behalf=for_context(self._context))
        except MiraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="room_quiet_failed",
                translation_placeholders={"room": self.area, "error": str(err)},
            ) from err
        data = self.coordinator.data or {}
        rooms = [a for a in data.get("quiet_rooms") or [] if a != self.area] + ([self.area] if enabled else [])
        self.coordinator.async_set_updated_data({**data, "quiet_rooms": sorted(rooms)})
