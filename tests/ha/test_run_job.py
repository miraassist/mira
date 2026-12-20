"""mira.run_job, the integration's side (mira-app docs/spec/run-job.md, step 2): an automation starts a scheduled
job; an error of the service is the action's error; an older service is refused before calling (RJ-06, RJ-07)."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.mira.const import DOMAIN, RUN_JOB_SERVICE

from .conftest import AGENT_URL
from .test_entities import _setup

ROUTE = f"{AGENT_URL}/v1/jobs/briefing/morgens/run"


def _older(version: str) -> str:
    major, minor, _ = version.split(".")
    return f"{major}.{int(minor) - 1}.9"


async def test_rj06_the_action_starts_the_job(hass, aioclient_mock, entry):
    # Given a service with the route
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": RUN_JOB_SERVICE})
    aioclient_mock.post(ROUTE, status=202, json={"started": True})
    # When mira.run_job is called with skill briefing and job morgens
    await hass.services.async_call(DOMAIN, "run_job", {"skill": "briefing", "job": "morgens"}, blocking=True)
    # Then the integration calls the route and returns without waiting for the run
    calls = [c for c in aioclient_mock.mock_calls if str(c[1]) == ROUTE]
    assert len(calls) == 1 and calls[0][0] == "POST"


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, 'briefing has no job "morgens"'), (400, "the skill briefing is off"), (409, "runs already")],
)
async def test_rj06_an_error_of_the_service_is_the_actions_error(hass, aioclient_mock, entry, status, error):
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": RUN_JOB_SERVICE})
    aioclient_mock.post(ROUTE, status=status, json={"error": error})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "run_job", {"skill": "briefing", "job": "morgens"}, blocking=True)
    assert err.value.translation_key == "run_job_failed"
    assert error in err.value.translation_placeholders["error"]
    assert err.value.translation_placeholders["job"] == "morgens"


async def test_rj07_an_older_service_is_refused_before_calling(hass, aioclient_mock, entry):
    # Given the service's version is older than the one with the route
    older = _older(RUN_JOB_SERVICE)
    await _setup(hass, entry, aioclient_mock, status={"pending_messages": 0, "version": older})
    aioclient_mock.post(ROUTE, status=404, json={"error": "not found"})
    # When mira.run_job is called
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "run_job", {"skill": "briefing", "job": "morgens"}, blocking=True)
    # Then the action fails naming the service version needed, and nothing is called
    assert err.value.translation_key == "run_job_needs_update"
    assert err.value.translation_placeholders == {"minimum": RUN_JOB_SERVICE, "service": older}
    assert not [c for c in aioclient_mock.mock_calls if str(c[1]) == ROUTE]
