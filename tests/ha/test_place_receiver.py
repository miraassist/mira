"""A part of the house as a message's receiver, the integration's side (mira-app docs/spec/room-receiver.md,
step 3): mira.send_message and mira.assess pass area, floor and label on; an older service is refused before
calling (RE-15, RE-16)."""

from __future__ import annotations

import json

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.mira.const import DOMAIN, PLACE_RECEIVER_SERVICE

from .conftest import AGENT_URL
from .test_entities import _setup

MESSAGES = f"{AGENT_URL}/v1/messages"
ASSESS = f"{AGENT_URL}/v1/assess"


def _older(version: str) -> str:
    major, minor, _ = version.split(".")
    return f"{major}.{int(minor) - 1}.9"


def _sent(aioclient_mock, url: str) -> list[dict]:
    out = []
    for call in aioclient_mock.mock_calls:
        if str(call[1]) == url:
            body = call[2]
            out.append(body if isinstance(body, dict) else json.loads(body))
    return out


@pytest.mark.parametrize(("field", "value"), [("area", "kueche"), ("floor", "obergeschoss"), ("label", "wohnung_oben")])
async def test_re15_the_integration_passes_the_fields_on(hass, aioclient_mock, entry, field, value):
    # Given a service that knows places as receivers
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": PLACE_RECEIVER_SERVICE})
    aioclient_mock.post(MESSAGES, status=201, json={"created": True, "id": "m1"})
    aioclient_mock.post(ASSESS, status=200, json={"importance": 1, "spoken": "x", "message_id": "m2"})
    # When mira.send_message and mira.assess are called with one of them
    await hass.services.async_call(
        DOMAIN,
        "send_message",
        {"text": "Die Waschmaschine ist fertig.", field: value},
        blocking=True,
        return_response=True,
    )
    await hass.services.async_call(
        DOMAIN, "assess", {"goal": "Waschmaschine", field: value}, blocking=True, return_response=True
    )
    # Then the request to the service carries the one id under its field
    (message,) = _sent(aioclient_mock, MESSAGES)
    (assessment,) = _sent(aioclient_mock, ASSESS)
    assert message[field] == value and assessment[field] == value


async def test_re16_an_older_service_is_refused(hass, aioclient_mock, entry):
    # Given the service's version is older than the one that knows rooms as receivers
    older = _older(PLACE_RECEIVER_SERVICE)
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": older})
    aioclient_mock.post(MESSAGES, status=201, json={"created": True, "id": "m1"})
    # When mira.send_message is called with area
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "send_message", {"text": "x", "area": "kueche"}, blocking=True, return_response=True
        )
    # Then the action fails naming the service version needed, and nothing is sent
    assert err.value.translation_key == "place_needs_update"
    assert err.value.translation_placeholders == {"minimum": PLACE_RECEIVER_SERVICE, "service": older}
    assert not _sent(aioclient_mock, MESSAGES)
    # A message without a place still goes to the older service
    await hass.services.async_call(DOMAIN, "send_message", {"text": "y"}, blocking=True, return_response=True)
    assert len(_sent(aioclient_mock, MESSAGES)) == 1
