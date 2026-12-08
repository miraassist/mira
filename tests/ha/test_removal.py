"""Removing Mira (docs/spec/removal.md, step 2): the service cleans up its
automations, scripts and blueprints before it lets go, and Mira's labels
go."""

import pytest
from homeassistant.helpers import label_registry as lr

from custom_components.mira import async_remove_entry
from custom_components.mira.access import rejoin_token
from custom_components.mira.labels import _LABELS, LABEL_CONFIRM, LABEL_TASKS, ensure_labels

from .conftest import AGENT_ID, AGENT_URL


def _paths(aioclient_mock):
    return [(method, str(url).removeprefix(AGENT_URL)) for method, url, *_ in aioclient_mock.mock_calls]


async def test_UN07_the_service_cleans_up_before_it_lets_go(hass, aioclient_mock, entry, caplog):
    aioclient_mock.delete(f"{AGENT_URL}/v1/ui/ha", json={})
    aioclient_mock.post(
        f"{AGENT_URL}/v1/cleanup",
        json={"automations": 12, "scripts": 2, "blueprints": 9, "kept": ["mira/device_run.yaml"], "failed": []},
    )
    aioclient_mock.post(f"{AGENT_URL}/v1/unpair", json={"status": "ok"})
    await async_remove_entry(hass, entry)
    calls = _paths(aioclient_mock)
    assert calls.index(("POST", "/v1/cleanup")) < calls.index(("POST", "/v1/unpair"))
    assert "Mira cleaned up: 12 automations, 2 scripts, 9 blueprints deleted" in caplog.text
    assert "Mira's blueprint mira/device_run.yaml stays" in caplog.text


@pytest.mark.parametrize("answer", [{"status": 404, "json": {"error": "not found"}}, {"exc": TimeoutError()}])
async def test_UN08_a_service_that_cannot_clean_up_is_warned_about(hass, aioclient_mock, entry, caplog, answer):
    aioclient_mock.delete(f"{AGENT_URL}/v1/ui/ha", json={})
    aioclient_mock.post(f"{AGENT_URL}/v1/cleanup", **answer)
    aioclient_mock.post(f"{AGENT_URL}/v1/unpair", json={"status": "ok"})
    await async_remove_entry(hass, entry)
    assert "Mira's automations, scripts and blueprints stay in Home Assistant" in caplog.text
    assert ("POST", "/v1/unpair") in _paths(aioclient_mock)
    assert await rejoin_token(hass, AGENT_ID) == "secret"


async def test_UN09_mira_s_labels_go(hass, aioclient_mock, entry):
    ensure_labels(hass)
    labels = lr.async_get(hass)
    labels.async_delete(LABEL_CONFIRM)
    other = labels.async_create("Küche")
    aioclient_mock.delete(f"{AGENT_URL}/v1/ui/ha", json={})
    aioclient_mock.post(f"{AGENT_URL}/v1/cleanup", status=503, json={"error": "home assistant is not connected"})
    aioclient_mock.post(f"{AGENT_URL}/v1/unpair", json={"status": "ok"})
    await async_remove_entry(hass, entry)
    assert all(labels.async_get_label(label_id) is None for label_id in _LABELS)
    assert labels.async_get_label(LABEL_TASKS) is None
    assert labels.async_get_label(other.label_id) is not None
