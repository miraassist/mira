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


async def test_routines_problem_is_a_repair_of_its_own(hass, aioclient_mock, entry):
    """A recorder that keeps too little for the routines is a repair of its
    own, not Mira's general text (docs/spec/routines.md in miraassist/mira-app,
    decision 12; docs/spec/repairs.md)."""
    problem = {
        "source": "routines",
        "name": "recorder",
        "text": "Home Assistant hebt seinen Verlauf nur 10 Tage auf.",
    }
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "routines_recorder")
    assert issue is not None and issue.translation_key == "routines_problem"
    assert issue.translation_placeholders["text"] == problem["text"]

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": []})
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "routines_recorder") is None


def _status(*problems):
    return {"pending_messages": 0, "quiet_mode": False, "problems": list(problems)}


URGENT = {
    "source": "urgent_call",
    "name": "Elke",
    "text": "Bei einer dringenden Nachricht ruft Mira an, doch für „Elke“ steht kein Kontakt im Telefonbuch der FRITZ!Box.",
    "kind": "no_contact",
}


async def test_UC11_the_repair_of_an_urgent_call_is_written_in_the_users_language(hass, aioclient_mock, entry):
    """Its own title and text from the translations, not the skill's, and
    not the service's sentence in Mira's language."""
    several = {"source": "urgent_call", "name": "Anna", "text": "…", "kind": "several", "args": {"names": "A, B"}}
    number = {"source": "urgent_call", "name": "Ben", "text": "…", "kind": "no_number", "args": {"contact": "Ben B"}}
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status(URGENT, several, number))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    for issue_id, key, placeholders in [
        ("urgent_call_Elke", "urgent_call_no_contact", {"name": "Elke"}),
        ("urgent_call_Anna", "urgent_call_several", {"name": "Anna", "names": "A, B"}),
        ("urgent_call_Ben", "urgent_call_no_number", {"name": "Ben", "contact": "Ben B"}),
    ]:
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None, issue_id
        assert issue.translation_key == key
        assert issue.translation_placeholders == placeholders


async def test_UC11_an_urgent_call_without_its_words_keeps_its_own_title(hass, aioclient_mock, entry, caplog):
    """An older service sends no kind: the urgent call's title with its
    text, quietly; a case without the words it needs is named in the log."""
    older = {k: v for k, v in URGENT.items() if k != "kind"}
    broken = {"source": "urgent_call", "name": "Anna", "text": "…", "kind": "several"}
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status(older, broken))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "urgent_call_Elke")
    assert issue.translation_key == "urgent_call_problem"
    assert issue.translation_placeholders == {"name": "Elke", "text": URGENT["text"]}
    assert registry.async_get_issue(DOMAIN, "urgent_call_Anna").translation_key == "urgent_call_problem"
    assert "unknown urgent call of the kind 'several'" in caplog.text
    assert "kind ''" not in caplog.text


async def test_UC12_the_repair_of_an_urgent_call_goes_away_when_it_is_fixed(hass, aioclient_mock, entry):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status(URGENT))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "urgent_call_Elke") is not None

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status())
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "urgent_call_Elke") is None


async def test_UC13_an_unknown_source_is_shown_neutrally(hass, aioclient_mock, entry, caplog):
    """Never another kind's title; a warning names the source, once; gone
    with the problem."""
    newer = {"source": "doorbell", "name": "Tür", "text": "Die Klingel antwortet nicht."}
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status(newer))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "problem_doorbell_Tür")
    assert issue.translation_key == "mira_problem"
    assert issue.translation_placeholders == {"name": "Tür", "text": newer["text"]}
    assert caplog.text.count("unknown source 'doorbell'") == 1
    await entry.runtime_data.coordinator.async_refresh()
    assert caplog.text.count("unknown source 'doorbell'") == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=_status())
    await entry.runtime_data.coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, "problem_doorbell_Tür") is None


async def test_LG38_the_integration_shows_a_problem_with_a_title_as_it_comes(hass, aioclient_mock, entry):
    """A newer service sends the whole repair in the server language (docs/spec/i18n.md in miraassist/mira-app,
    decision 14): shown through mira_text, which is only its placeholders."""
    problem = dict(
        PROBLEM, title="The skill abfall is not running", description="Mira started without it. x\n\nCheck it."
    )
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, "skill_abfall")
    assert issue is not None and issue.translation_key == "mira_text"
    assert issue.translation_placeholders == {
        "title": "The skill abfall is not running",
        "description": "Mira started without it. x\n\nCheck it.",
    }


async def test_LG39_a_problem_without_a_title_keeps_todays_repair(hass, aioclient_mock, entry):
    """An older service sends no title: the repair of its source, as before."""
    problem = dict(PROBLEM, title="", description="")
    aioclient_mock.get(
        f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False, "problems": [problem]}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, "skill_abfall")
    assert issue is not None and issue.translation_key == "skill_problem"
    assert issue.translation_placeholders == {"name": "abfall", "text": PROBLEM["text"]}
