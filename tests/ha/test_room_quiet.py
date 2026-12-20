"""Quiet mode per room, the integration's side (mira-app docs/spec/room-quiet.md, step 2): a switch per room in its
area, mira.set_quiet as an entity action, the switch following the status, an older service (RQ-09 to RQ-12)."""

from __future__ import annotations

import logging

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import label_registry as lr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.mira.const import DOMAIN, ROOM_QUIET_SERVICE

from .conftest import AGENT_URL
from .test_rooms import _satellite

STATUS = {"pending_messages": 0, "quiet_mode": False, "version": ROOM_QUIET_SERVICE, "quiet_rooms": []}


def _room_switches(hass) -> dict[str, er.RegistryEntry]:
    """Mira's room switches by the room they are for."""
    out = {}
    for e in er.async_get(hass).entities.values():
        if e.platform == DOMAIN and e.domain == "switch" and "_quiet_mode_" in (e.unique_id or ""):
            out[e.unique_id.rsplit("_quiet_mode_", 1)[1]] = e
    return out


async def _setup(hass, entry, aioclient_mock, status=None):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status or STATUS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _area(hass, name):
    return ar.async_get(hass).async_get_area_by_name(name).id


async def test_rq09_a_switch_per_room_in_its_area(hass, aioclient_mock, entry):
    # Given a service that knows quiet rooms, and two rooms with a satellite
    _satellite(hass, "bett", "Schlafzimmer")
    _, herd = _satellite(hass, "herd", "Küche")
    await _setup(hass, entry, aioclient_mock)
    # Then the integration makes one switch per room, without an entity category
    switches = _room_switches(hass)
    assert set(switches) == {_area(hass, "Schlafzimmer"), _area(hass, "Küche")}
    for area, e in switches.items():
        assert e.entity_category is None
        # And puts each into its room's area by the area's id
        assert e.area_id == area
    sleep = switches[_area(hass, "Schlafzimmer")]
    assert hass.states.get(sleep.entity_id).name.endswith("Quiet mode Schlafzimmer")
    # once: a switch the user moved stays where it is
    office = ar.async_get(hass).async_get_or_create("Büro").id
    er.async_get(hass).async_update_entity(sleep.entity_id, area_id=office)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(sleep.entity_id).area_id == office
    # A room without a satellite any more takes its switch along (decision 8)
    kitchen = _area(hass, "Küche")
    dr.async_get(hass).async_update_device(herd, area_id=None)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert kitchen not in _room_switches(hass)


async def test_rq10_set_quiet_reaches_only_miras_switches(hass, aioclient_mock, entry):
    # Given a floor with the Schlafzimmer's quiet switch and a socket switch
    _satellite(hass, "bett", "Schlafzimmer")
    floor = fr.async_get(hass).async_create("Obergeschoss")
    ar.async_get(hass).async_update(_area(hass, "Schlafzimmer"), floor_id=floor.floor_id)
    other = MockConfigEntry(domain="kitchen_sink")
    other.add_to_hass(hass)
    socket = er.async_get(hass).async_get_or_create("switch", "kitchen_sink", "steckdose", config_entry=other)
    er.async_get(hass).async_update_entity(socket.entity_id, area_id=_area(hass, "Schlafzimmer"))
    hass.states.async_set(socket.entity_id, "off")
    await _setup(hass, entry, aioclient_mock)
    area = _area(hass, "Schlafzimmer")
    aioclient_mock.put(f"{AGENT_URL}/v1/rooms/{area}/quiet_mode", json={"area": area, "quiet_mode": True})
    turned = []
    hass.services.async_register("switch", "turn_on", lambda call: turned.append(call.data))
    # When mira.set_quiet with quiet true is aimed at the floor
    await hass.services.async_call(DOMAIN, "set_quiet", {"quiet": True, "floor_id": floor.floor_id}, blocking=True)
    # Then the Schlafzimmer's quiet mode is on and the socket is not touched
    puts = [
        c for c in aioclient_mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith(f"/v1/rooms/{area}/quiet_mode")
    ]
    assert len(puts) == 1 and puts[0][2] == {"enabled": True}
    assert hass.states.get(_room_switches(hass)[area].entity_id).state == "on"
    assert hass.states.get(socket.entity_id).state == "off" and not turned
    assert not [c for c in aioclient_mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith("/v1/quiet_mode")]
    # And so with a label on the area
    label = lr.async_get(hass).async_create("Schlafen")
    ar.async_get(hass).async_update(area, labels={label.label_id})
    aioclient_mock.put(f"{AGENT_URL}/v1/rooms/{area}/quiet_mode", json={"area": area, "quiet_mode": False})
    await hass.services.async_call(DOMAIN, "set_quiet", {"quiet": False, "label_id": label.label_id}, blocking=True)
    puts = [
        c for c in aioclient_mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith(f"/v1/rooms/{area}/quiet_mode")
    ]
    assert len(puts) == 2 and puts[1][2] == {"enabled": False}
    assert hass.states.get(_room_switches(hass)[area].entity_id).state == "off"
    assert hass.states.get(socket.entity_id).state == "off" and not turned


async def test_rq11_the_switch_follows_the_status(hass, aioclient_mock, entry):
    _satellite(hass, "bett", "Schlafzimmer")
    _satellite(hass, "herd", "Küche")
    kitchen = None
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    kitchen = _area(hass, "Küche")
    # When the status's quiet_rooms name the Küche
    entry.runtime_data.coordinator.async_set_updated_data({**STATUS, "quiet_rooms": [kitchen]})
    await hass.async_block_till_done()
    # Then the Küche's switch is on, the others off
    switches = _room_switches(hass)
    assert hass.states.get(switches[kitchen].entity_id).state == "on"
    assert hass.states.get(switches[_area(hass, "Schlafzimmer")].entity_id).state == "off"


def _older(version: str) -> str:
    major, minor, _ = version.split(".")
    return f"{major}.{int(minor) - 1}.9"


async def test_rq12_an_older_service(hass, aioclient_mock, entry, caplog):
    # Given the service's version is older than the one with the route
    _satellite(hass, "bett", "Schlafzimmer")
    older = _older(ROOM_QUIET_SERVICE)
    caplog.set_level(logging.WARNING)
    await _setup(hass, entry, aioclient_mock, {**STATUS, "version": older, "quiet_rooms": None})
    # Then the integration makes no room switches and logs once which version is needed
    assert not _room_switches(hass)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    lines = [r for r in caplog.records if "no quiet mode per room" in r.getMessage()]
    assert len(lines) == 1 and ROOM_QUIET_SERVICE in lines[0].getMessage()


async def test_rq12_set_quiet_on_a_room_switch_of_an_older_service_names_the_version(hass, aioclient_mock, entry):
    # A room switch made before (the service was newer), the service now older
    _satellite(hass, "bett", "Schlafzimmer")
    await _setup(hass, entry, aioclient_mock)
    area = _area(hass, "Schlafzimmer")
    coordinator = entry.runtime_data.coordinator
    older = _older(ROOM_QUIET_SERVICE)
    coordinator.async_set_updated_data({**STATUS, "version": older})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "set_quiet", {"quiet": True, "entity_id": _room_switches(hass)[area].entity_id}, blocking=True
        )
    assert err.value.translation_key == "room_quiet_needs_update"
    assert err.value.translation_placeholders == {"minimum": ROOM_QUIET_SERVICE, "service": older}
