"""update.mira_service: a newer Mira service, shown under Settings → Updates
where the service runs as a container of its own, not as the HA app
(mira-app docs/spec/service-update.md, steps 6 and 7)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MiraConfigEntry
from .coordinator import MiraCoordinator
from .entity import MiraEntity

KEY = "service"


def _shows(status: dict[str, Any] | None) -> bool:
    """A status the entity is made for: the service names its newest release
    and is not the HA app (decisions 5, 6 and 9)."""
    return bool(status) and bool(status.get("latest_version")) and not status.get("runs_as_app")


async def async_setup_entry(
    hass: HomeAssistant, entry: MiraConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    added = False

    @callback
    def _add_when_known() -> None:
        # The service reads GitHub only after its start: the entity comes
        # with the first status that names a release.
        nonlocal added
        if not added and _shows(coordinator.data):
            added = True
            async_add_entities([ServiceUpdate(coordinator, KEY)])

    _add_when_known()
    entry.async_on_unload(coordinator.async_add_listener(_add_when_known))


class ServiceUpdate(MiraEntity, UpdateEntity):
    """The Mira service's version and its newest release. No install: a
    container is updated by its user."""

    _attr_icon = "mdi:package-up"

    def __init__(self, coordinator: MiraCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        # The last newest release, kept while a status names none (step 7).
        self._latest: dict[str, Any] = {}
        self._take(coordinator.data)

    def _take(self, status: dict[str, Any] | None) -> None:
        if status and status.get("latest_version"):
            release = status.get("latest_release") or {}
            self._latest = {
                "version": str(status["latest_version"]),
                "title": str(release.get("title") or "")[:255],
                "url": str(release.get("url") or "") or None,
            }

    @callback
    def _handle_coordinator_update(self) -> None:
        self._take(self.coordinator.data)
        super()._handle_coordinator_update()

    @property
    def installed_version(self) -> str | None:
        version = (self.coordinator.data or {}).get("version")
        return str(version).removeprefix("v") if version else None

    @property
    def latest_version(self) -> str | None:
        return self._latest.get("version") or self.installed_version

    @property
    def release_summary(self) -> str | None:
        return self._latest.get("title") or None

    @property
    def release_url(self) -> str | None:
        return self._latest.get("url")
