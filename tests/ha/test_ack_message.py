"""mira.ack_message, the integration's side (docs/spec/urgent-calls.md, decision 14): an automation acknowledges a
message through the route Mira's page uses; an unknown id fails naming it (UC-18, UC-19)."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.mira.const import DOMAIN

from .conftest import AGENT_URL
from .test_entities import _setup


async def test_UC18_mira_ack_message_acknowledges_the_message(hass, aioclient_mock, entry):
    # Given an automation calls mira.ack_message with a message's id
    await _setup(hass, entry, aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/ui/messages/m%2F1/ack", json={"acked": True})
    await hass.services.async_call(DOMAIN, "ack_message", {"message_id": "m/1"}, blocking=True)
    # Then the integration asks the service to acknowledge that message
    assert any(str(c[1]).endswith("/v1/ui/messages/m%2F1/ack") for c in aioclient_mock.mock_calls)


async def test_UC19_mira_ack_message_with_an_unknown_id_names_it(hass, aioclient_mock, entry):
    # Given the service answers 404 for the id
    await _setup(hass, entry, aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/ui/messages/m9/ack", status=404, json={"error": "no such message"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "ack_message", {"message_id": "m9"}, blocking=True)
    # Then the action fails with "Mira knows no message with this id", naming the id
    assert err.value.translation_key == "ack_unknown_message"
    assert "m9" in str(err.value)


async def test_mira_ack_message_service_error_names_it(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/ui/messages/m1/ack", status=500, json={"error": "database is locked"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "ack_message", {"message_id": "m1"}, blocking=True)
    assert (
        err.value.translation_key == "ack_failed"
        and "database is locked" in err.value.translation_placeholders["error"]
    )
