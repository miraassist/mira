"""What did not start at the agent shows in Home Assistant as a repair."""

from homeassistant.helpers import issue_registry as ir

from custom_components.mira.const import DOMAIN

from .conftest import AGENT_URL

PROBLEM = {
    "source": "skill",
    "name": "abfall",
    "text": "Die Einstellung „calendar“ fehlt in der mira.yaml unter skills.enabled.",
}


async def test_skill_problem_is_a_repair_until_it_is_gone(hass, aioclient_mock, entry):
    status = {"pending_messages": 0, "quiet_mode": False, "problems": [PROBLEM]}
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "skill_abfall")
    assert issue is not None
    assert issue.translation_key == "skill_problem"
    assert issue.translation_placeholders == {"name": "abfall", "text": PROBLEM["text"]}
    assert issue.severity is ir.IssueSeverity.WARNING and not issue.is_fixable

    # Fixed and restarted: the agent reports nothing, the repair goes away.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "skill_abfall") is None


async def test_agent_problem_is_a_repair_of_its_own(hass, aioclient_mock, entry):
    """A YAML agent that does not fit says so as an agent, and goes away like a skill's."""
    problem = {"source": "agent", "name": "plauder", "text": "Der Kontext „conversation“ geht hier nicht."}
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "agent_plauder")
    assert issue is not None and issue.translation_key == "agent_problem"

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "agent_plauder") is None


async def test_hook_problem_is_a_repair_of_its_own(hass, aioclient_mock, entry):
    """A household hook that does not load says so as a hook (docs/spec/hooks.md)."""
    problem = {"source": "hook", "name": "tuer.star", "text": "Der Hook ist nicht aktiv: DESCRIPTION is missing"}
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "hook_tuer.star")
    assert issue is not None and issue.translation_key == "hook_problem"

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "hook_tuer.star") is None


# HP-06 The repair for the source ha comes and goes
async def test_hp06_the_repair_for_the_source_ha_comes_and_goes(hass, aioclient_mock, entry):
    # Given the Mira service reports the problem "prompt" of the source "ha"
    problem = {"source": "ha", "name": "prompt", "text": "Der Grund: Unknown prompt: Assist"}
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Then Home Assistant shows the repair that Mira does not get the description of the house
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "ha_prompt")
    assert issue is not None and issue.translation_key == "ha_problem"
    assert issue.translation_placeholders == {"name": "prompt", "text": problem["text"]}

    # When the problem is gone from the status
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    # Then the repair is gone
    assert registry.async_get_issue(DOMAIN, "ha_prompt") is None


# MO-55 The integration shows the model's problem as a repair
async def test_MO55_the_integration_shows_the_models_problem_as_a_repair(hass, aioclient_mock, entry):
    problem = {
        "source": "model",
        "name": "smart",
        "text": "Der Server lehnt den Schlüssel ab (llm server returned 401).",
    }
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "model_smart")
    assert issue is not None and issue.translation_key == "model_problem"
    assert issue.translation_placeholders == {"name": "smart", "text": problem["text"]}

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "model_smart") is None


async def test_PA01_entries_mira_cannot_read_are_a_repair(hass, aioclient_mock, entry):
    """PA-01 (docs/spec/parsing.md): the service's problem of the source
    registry is the repair registry_problem, gone with it."""
    problem = {"source": "registry", "name": "registry", "text": "Diese Einträge kann Mira nicht lesen: dev-bad."}
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "registry_registry")
    assert issue is not None and issue.translation_key == "registry_problem"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "registry_registry") is None


# MF-15 The integration shows the moving problem as its own repair
# (docs/spec/main-in-file.md in miraassist/mira-app)
async def test_MF15_the_integration_shows_the_moving_problem_as_its_own_repair(hass, aioclient_mock, entry):
    # Given /v1/status with a problem of source "model_file"
    problem = {
        "source": "model_file",
        "name": "main",
        "text": "/config/mira.yaml: /config/mira.yaml is read-only: change it by hand",
    }
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    # When the integration reads it
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Then a repair "Mira kann ihr KI-Modell nicht in die mira.yaml übernehmen" shows the cause
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "model_file_main")
    assert issue is not None and issue.translation_key == "model_file_problem"
    assert issue.translation_placeholders == {"name": "main", "text": problem["text"]}
    # And it goes when the problem is gone
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "model_file_main") is None


async def test_picture_problem_is_a_repair_of_its_own(hass, aioclient_mock, entry):
    """Home Assistant without an image generator says so as Mira's pictures,
    not as a skill (docs/spec/pictures.md in miraassist/mira-app, Errors)."""
    problem = {
        "source": "picture",
        "name": "draw_picture",
        "text": "Home Assistant hat kein Bild gemalt: No entity_id provided and no preferred entity set",
    }
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "picture_draw_picture")
    assert issue is not None and issue.translation_key == "picture_problem"

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "picture_draw_picture") is None
