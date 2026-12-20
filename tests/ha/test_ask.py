"""mira.ask, the integration's side (mira-app docs/spec/automation-question.md, step 2): the action passes the
question on and answers with its id at once; an older service is refused before calling (QA-10, QA-11)."""

from __future__ import annotations

import json

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.mira.const import DOMAIN, QUESTION_SERVICE

from .conftest import AGENT_URL
from .test_entities import _setup

ROUTE = f"{AGENT_URL}/v1/questions"


def _older(version: str) -> str:
    major, minor, _ = version.split(".")
    return f"{major}.{int(minor) - 1}.9"


def _sent(aioclient_mock) -> list[dict]:
    out = []
    for call in aioclient_mock.mock_calls:
        if str(call[1]) == ROUTE:
            body = call[2]
            out.append(body if isinstance(body, dict) else json.loads(body))
    return out


async def test_qa10_the_action_answers_with_the_question_id(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": QUESTION_SERVICE})
    aioclient_mock.post(ROUTE, status=201, json={"question_id": "q1"})
    got = await hass.services.async_call(
        DOMAIN,
        "ask",
        {
            "question": "Soll der Sauger jetzt los?",
            "answers": ["ja", "nein"],
            "expires_in": {"hours": 1},
            "area": "kueche",
        },
        blocking=True,
        return_response=True,
    )
    assert got == {"question_id": "q1"}
    (sent,) = _sent(aioclient_mock)
    assert sent == {
        "question": "Soll der Sauger jetzt los?",
        "answers": ["ja", "nein"],
        "expires_in": 3600,
        "area": "kueche",
    }


async def test_qa10_an_error_of_the_service_is_the_actions_error(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": QUESTION_SERVICE})
    aioclient_mock.post(ROUTE, status=400, json={"error": "at most 10 answers (got 11)"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "ask", {"question": "x", "expires_in": {"minutes": 5}}, blocking=True, return_response=True
        )
    assert err.value.translation_key == "ask_failed"
    assert "at most 10 answers" in err.value.translation_placeholders["error"]


async def test_qa11_an_older_service_is_refused_by_the_integration(hass, aioclient_mock, entry):
    older = _older(QUESTION_SERVICE)
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": older})
    aioclient_mock.post(ROUTE, status=404, json={"error": "not found"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "ask", {"question": "x", "expires_in": {"minutes": 5}}, blocking=True, return_response=True
        )
    assert err.value.translation_key == "ask_needs_update"
    assert err.value.translation_placeholders == {"minimum": QUESTION_SERVICE, "service": older}
    assert not _sent(aioclient_mock)


async def test_qa12_an_unquoted_yes_or_no_is_refused_with_a_hint(hass, aioclient_mock, entry):
    # answers: [yes, no] in YAML arrives as booleans; taken as text they would
    # be "True" and "False", and no automation would match its answer.
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": QUESTION_SERVICE})
    aioclient_mock.post(ROUTE, status=201, json={"question_id": "q1"})
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "ask",
            {"question": "Shall it go now?", "answers": [True, False], "expires_in": {"hours": 1}},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "ask_answer_not_text"
    assert err.value.translation_placeholders == {"value": "true"}
    assert not _sent(aioclient_mock)
