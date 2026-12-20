"""update.mira_service: a newer Mira service (mira-app docs/spec/service-update.md, step 2)."""

from homeassistant.components.update import (
    ATTR_INSTALLED_VERSION,
    ATTR_LATEST_VERSION,
    ATTR_RELEASE_SUMMARY,
    ATTR_RELEASE_URL,
)
from homeassistant.components.update.const import UpdateEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_OFF, STATE_ON

from .conftest import AGENT_URL

UPDATE = "update.mira_service"
NEWER = {
    "version": "0.54.0",
    "latest_version": "0.55.0",
    "latest_release": {
        "title": "0.55.0: Something new",
        "url": "https://github.com/miraassist/mira-app/releases/tag/v0.55.0",
    },
}


async def _setup(hass, entry, aioclient_mock, status):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _status(hass, entry, aioclient_mock, status):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_nv07_the_update_entity(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, NEWER)
    state = hass.states.get(UPDATE)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_INSTALLED_VERSION] == "0.54.0"
    assert state.attributes[ATTR_LATEST_VERSION] == "0.55.0"
    assert state.attributes[ATTR_RELEASE_SUMMARY] == "0.55.0: Something new"
    assert state.attributes[ATTR_RELEASE_URL] == "https://github.com/miraassist/mira-app/releases/tag/v0.55.0"
    assert not state.attributes[ATTR_SUPPORTED_FEATURES] & UpdateEntityFeature.INSTALL
    # Updated: Home Assistant compares and shows no update.
    await _status(hass, entry, aioclient_mock, {**NEWER, "version": "0.55.0"})
    assert hass.states.get(UPDATE).state == STATE_OFF


async def test_nv08_no_entity_in_the_app_or_with_an_older_service(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, {**NEWER, "runs_as_app": True})
    assert hass.states.get(UPDATE) is None
    await _status(hass, entry, aioclient_mock, {"version": "0.53.0"})
    assert hass.states.get(UPDATE) is None


async def test_nv08_the_entity_comes_with_the_first_release_named(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, {"version": "0.54.0"})
    assert hass.states.get(UPDATE) is None
    await _status(hass, entry, aioclient_mock, NEWER)
    assert hass.states.get(UPDATE).state == STATE_ON


async def test_nv09_the_newest_release_does_not_blink_away(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, NEWER)
    await _status(hass, entry, aioclient_mock, {"version": "0.54.0"})
    state = hass.states.get(UPDATE)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_LATEST_VERSION] == "0.55.0"
