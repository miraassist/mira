"""How long Home Assistant's recorder keeps, told with the status call
(docs/spec/routines.md in miraassist/mira-app, step 9), against Home
Assistant's real recorder."""

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from .conftest import AGENT_URL

STATUS = {"pending_messages": 0, "quiet_mode": False, "problems": []}


@pytest.fixture
async def mock_recorder_before_hass(async_test_recorder):
    """The recorder's test database is prepared before hass."""


def _asked(aioclient_mock) -> list[dict[str, str]]:
    return [
        dict(url.query)
        for method, url, _, _ in aioclient_mock.mock_calls
        if method == "GET" and url.path == "/v1/status"
    ]


@pytest.mark.parametrize(
    "recorder_config", [{"purge_keep_days": 42, "auto_purge": True, "include": {"domains": ["light"]}}]
)
async def test_ro36_the_integration_tells_how_long_the_recorder_keeps(recorder_mock, hass, aioclient_mock, entry):
    """RO-36: an include list without the sun, 42 days: the days, that old
    states are deleted, and the time of the oldest state; without a state no
    time."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    hass.states.async_set("sun.sun", "above_horizon")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()
    assert _asked(aioclient_mock)[-1] == {"recorder_keep_days": "42", "recorder_auto_purge": "true"}

    hass.states.async_set("light.hall", "on")
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()
    await entry.runtime_data.coordinator.async_refresh()
    oldest = int(hass.states.get("light.hall").last_updated_timestamp)
    assert _asked(aioclient_mock)[-1] == {
        "recorder_keep_days": "42",
        "recorder_auto_purge": "true",
        "recorder_oldest": str(oldest),
    }


@pytest.mark.parametrize("recorder_config", [{"purge_keep_days": 5, "auto_purge": False}])
async def test_ro36_a_recorder_that_deletes_nothing_is_told_so(recorder_mock, hass, aioclient_mock, entry):
    """RO-36: the automatic deletion switched off."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    asked = _asked(aioclient_mock)[-1]
    assert (asked["recorder_keep_days"], asked["recorder_auto_purge"]) == ("5", "false")


@pytest.mark.parametrize("recorder", [None, SimpleNamespace(auto_purge=True)], ids=["no recorder", "no keep_days"])
async def test_ro37_values_that_cannot_be_read_do_not_stop_the_status(hass, aioclient_mock, entry, caplog, recorder):
    """RO-37: both status calls go out without the values, and one warning
    names what failed."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    caplog.set_level(logging.WARNING)
    get = {"side_effect": KeyError("recorder_instance")} if recorder is None else {"return_value": recorder}
    with patch("custom_components.mira.coordinator.get_instance", **get):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await entry.runtime_data.coordinator.async_refresh()
    asked = _asked(aioclient_mock)
    assert len(asked) >= 2 and all(not q for q in asked)
    assert entry.runtime_data.coordinator.last_update_success
    warnings = [r.getMessage() for r in caplog.records if "Home Assistant's recorder keeps" in r.getMessage()]
    assert len(warnings) == 1
    assert ("without its recorder" if recorder is None else "keep_days") in warnings[0]
