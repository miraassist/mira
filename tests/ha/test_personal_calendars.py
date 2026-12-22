"""A person's own calendars and to-do lists (docs/spec/personal-calendars.md in
miraassist/mira-app, step 2): chosen in the person settings, sent to the
service, and a repair for one that is gone."""

import json
from datetime import timedelta
from pathlib import Path

from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.mira import RESEND_COOLDOWN
from custom_components.mira.const import DOMAIN

from .conftest import AGENT_URL
from .test_managed import STATUS, _fields, _form, _person, _puts


def _calendar(hass, entity, name, exposed=True):
    hass.states.async_set(entity, "off", {"friendly_name": name})
    async_expose_entity(hass, "conversation", entity, exposed)


async def test_ok10_the_integration_stores_and_sends_the_choice(
    hass, aioclient_mock, entry, hass_client, hass_admin_user
):
    """Chosen in the options form or on the panel, the own calendars and lists
    are stored on the person and sent to the service; the panel offers the
    exposed ones only; a form that leaves them out keeps them."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    anna = _person(hass, "anna", "Anna")
    _calendar(hass, "calendar.anna_privat", "Anna privat")
    _calendar(hass, "calendar.geheim", "Geheim", exposed=False)
    _calendar(hass, "todo.anna", "Anna")
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await _form(hass, entry, "persons")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Anna": _fields({"calendars": ["calendar.anna_privat"], "todo_lists": ["todo.anna"]})}
    )
    assert er.async_get(hass).async_get(anna).options[DOMAIN] == {
        "calendars": ["calendar.anna_privat"],
        "todo_lists": ["todo.anna"],
    }
    assert _puts(aioclient_mock)[-1]["persons"] == {
        "anna": {"entity": anna, "calendars": ["calendar.anna_privat"], "todo_lists": ["todo.anna"]}
    }
    client = await hass_client()
    body = await (await client.get("/api/mira/settings/persons")).json()
    assert [c["id"] for c in body["calendars"]] == ["calendar.anna_privat"]
    assert [c["id"] for c in body["todo_lists"]] == ["todo.anna"]
    assert body["items"][0]["settings"]["calendars"] == ["calendar.anna_privat"]
    # An older panel without the fields keeps them.
    assert (await client.put("/api/mira/settings/persons", json={anna: {"alone_is_me": True}})).status == 200
    assert er.async_get(hass).async_get(anna).options[DOMAIN]["calendars"] == ["calendar.anna_privat"]
    # The options form shows them: cleared there, they are gone.
    result = await _form(hass, entry, "persons")
    await hass.config_entries.options.async_configure(result["flow_id"], {"Anna": _fields({"alone_is_me": True})})
    assert er.async_get(hass).async_get(anna).options[DOMAIN] == {"alone_is_me": True}


async def test_ok11_an_entry_of_the_wrong_domain_is_refused(hass, aioclient_mock, entry, hass_client, hass_admin_user):
    """Nothing is stored, and the error names the entry."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    anna = _person(hass, "anna", "Anna")
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_client()
    for field, bad in (("calendars", "notify.anna"), ("todo_lists", "calendar.anna")):
        resp = await client.put("/api/mira/settings/persons", json={anna: {field: [bad]}})
        assert resp.status == 422
        assert bad in (await resp.json())["error"]
    assert DOMAIN not in er.async_get(hass).async_get(anna).options


async def test_ok12_a_repair_for_a_chosen_calendar_that_is_gone(
    hass, aioclient_mock, entry, hass_client, hass_admin_user
):
    """A chosen calendar that is no longer exposed is a repair naming the
    person and the calendar; exposed again, the repair is gone."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    anna = _person(hass, "anna", "Anna")
    _calendar(hass, "calendar.anna_arbeit", "Anna Arbeit")
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_client()
    assert (
        await client.put("/api/mira/settings/persons", json={anna: {"calendars": ["calendar.anna_arbeit"]}})
    ).status == 200
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"person_list_missing_{anna}") is None

    async def settle():
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=RESEND_COOLDOWN + 1), fire_all=True)
        await hass.async_block_till_done(wait_background_tasks=True)

    async_expose_entity(hass, "conversation", "calendar.anna_arbeit", False)
    await settle()
    issue = issues.async_get_issue(DOMAIN, f"person_list_missing_{anna}")
    assert issue is not None
    assert issue.translation_placeholders == {"name": "Anna", "entities": "calendar.anna_arbeit"}
    async_expose_entity(hass, "conversation", "calendar.anna_arbeit", True)
    await settle()
    assert issues.async_get_issue(DOMAIN, f"person_list_missing_{anna}") is None


def test_ok18_the_persons_step_says_own_calendars_come_by_voice_only_with_voice_recognition():
    """OK-18 (docs/spec/personal-calendars.md, decision 13): the options step
    "Persons" says in every language that a person's own calendars and lists
    come by voice only with voice recognition, in their own chat always."""
    base = Path(__file__).resolve().parents[2] / "custom_components" / "mira"
    want = {
        "strings.json": "by voice only with voice recognition; in your own chat always",
        "translations/en.json": "by voice only with voice recognition; in your own chat always",
        "translations/de.json": "per Sprache nur mit Stimmerkennung; im eigenen Chat immer",
        "translations/it.json": "a voce solo con il riconoscimento vocale; nella propria chat sempre",
    }
    for name, sentence in want.items():
        texts = json.loads((base / name).read_text(encoding="utf-8"))
        assert sentence in texts["options"]["step"]["persons"]["description"], name
