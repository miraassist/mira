"""Characters: an agent per character, the field with each turn, the
options' menu "Characters" (docs/spec/characters.md in miraassist/mira-app,
step 3)."""

from homeassistant.components import conversation
from homeassistant.core import Context
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.mira.config_flow import FIELD_NAMES

from .conftest import AGENT_URL

STATUS = {"pending_messages": 0, "quiet_mode": False}
TWO = {**STATUS, "characters": [{"id": "billy", "name": "Billy"}, {"id": "robo", "name": "Robo"}]}


def _agents(hass):
    return sorted(e.entity_id for e in er.async_get(hass).entities.values() if e.domain == "conversation")


async def _setup(hass, aioclient_mock, entry, status):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass, aioclient_mock, entry, status):
    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{AGENT_URL}/v1/ui/ha", json={"managed": True})
    aioclient_mock.get(f"{AGENT_URL}/v1/health", json={"status": "ok"})
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_cr08_an_agent_per_character(hass, aioclient_mock, entry):
    """CR-08: the status lists billy and robo: three agents; robo removed,
    two; billy renamed, his device follows."""
    await _setup(hass, aioclient_mock, entry, TWO)
    assert _agents(hass) == ["conversation.billy", "conversation.mira", "conversation.robo"]
    assert hass.states.get("conversation.billy").attributes["friendly_name"] == "Billy"

    await _poll(hass, aioclient_mock, entry, {**STATUS, "characters": [{"id": "billy", "name": "Billy Bass"}]})
    assert _agents(hass) == ["conversation.billy", "conversation.mira"]
    devices = dr.async_get(hass)
    billy = devices.async_get_device_by_identifier(("mira", f"{entry.entry_id}:character:billy"), entry.entry_id)
    assert billy.name == "Billy Bass"
    assert devices.async_get_device_by_identifier(("mira", f"{entry.entry_id}:character:robo"), entry.entry_id) is None


async def test_cr09_a_characters_agent_sends_its_id(hass, aioclient_mock, entry):
    """CR-09: Billy's agent sends character "billy"; Mira's sends none."""
    await _setup(hass, aioclient_mock, entry, TWO)
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation", json={"text": "Blubb.", "conversation_id": "x"})
    for agent in ("conversation.billy", "conversation.mira"):
        await conversation.async_converse(hass, "Wer bist du?", None, Context(), language="de", agent_id=agent)
    sent = [c[2] for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation")]
    assert sent[0]["character"] == "billy"
    assert "character" not in sent[1]


async def test_cr10_older_partners_keep_working(hass, aioclient_mock, entry):
    """CR-10: an older service's status has no characters: only Mira's
    agent, and the menu says to update the service."""
    await _setup(hass, aioclient_mock, entry, STATUS)
    assert _agents(hass) == ["conversation.mira"]
    aioclient_mock.get(f"{AGENT_URL}/v1/ui/config", json={"persona": {"value": "Trocken."}})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "characters"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_characters"


async def test_cr21_the_options_edit_every_character_mira_first(hass, aioclient_mock, entry):
    """CR-21: a section for Mira (persona, model) and one per character
    (name, persona, model); saving sends persona, voice_model and the whole
    list, main as no model."""
    await _setup(hass, aioclient_mock, entry, {**STATUS, "characters": [{"id": "billy", "name": "Billy"}]})
    aioclient_mock.get(
        f"{AGENT_URL}/v1/ui/config",
        json={
            "persona": {"value": "Trocken."},
            "voice_model": {"value": ""},
            "characters": {"value": [{"id": "billy", "name": "Billy", "persona": "Ein Fisch.", "model": "lite"}]},
        },
    )
    aioclient_mock.get(f"{AGENT_URL}/v1/ui/edit", json={"models": {"main": {}, "lite": {}}})
    aioclient_mock.put(f"{AGENT_URL}/v1/ui/config", json={})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "characters"})
    assert result["step_id"] == "characters"
    assert [str(k) for k in result["data_schema"].schema] == ["Mira", "Billy"]
    n = FIELD_NAMES["en"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "Mira": {n["persona"]: " Freundlich. ", n["model"]: "lite"},
            "Billy": {n["name"]: "Billy Bass", n["persona"]: "Ein singender Fisch.", n["model"]: "main"},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    puts = [c[2] for c in aioclient_mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith("/v1/ui/config")]
    assert puts == [
        {
            "persona": "Freundlich.",
            "voice_model": "lite",
            "characters": [{"id": "billy", "name": "Billy Bass", "persona": "Ein singender Fisch.", "model": ""}],
        }
    ]


async def test_cr23_an_empty_persona_shows_its_starting_text(hass, aioclient_mock, entry):
    """CR-23: the service's persona is empty: Mira's section under
    "Characters" shows its starting text; "General" has no persona."""
    await _setup(hass, aioclient_mock, entry, STATUS)
    start = "Du bist Mira, die Sprachassistentin dieses Haushalts."
    aioclient_mock.get(
        f"{AGENT_URL}/v1/ui/config",
        json={
            "persona": {"value": "", "default": start},
            "voice_model": {"value": ""},
            "characters": {"value": []},
            "web_search": {"value": {"enabled": True}},
        },
    )
    aioclient_mock.get(f"{AGENT_URL}/v1/ui/edit", json={"models": {"main": {}}})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "characters"})
    mira = next(v for k, v in result["data_schema"].schema.items() if str(k) == "Mira")
    fields = {str(k): k for k in mira.schema.schema}
    assert fields[FIELD_NAMES["en"]["persona"]].description == {"suggested_value": start}
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "general"})
    assert "persona" not in {str(k) for k in result["data_schema"].schema}


async def test_cr28_the_options_switch_device_control(hass, aioclient_mock, entry):
    """CR-28: Billy's "Haus steuern" off sends device_control false; on again,
    the field is left out (on when absent)."""
    await _setup(hass, aioclient_mock, entry, {**STATUS, "characters": [{"id": "billy", "name": "Billy"}]})
    aioclient_mock.get(
        f"{AGENT_URL}/v1/ui/config",
        json={
            "persona": {"value": "Trocken."},
            "voice_model": {"value": ""},
            "characters": {"value": [{"id": "billy", "name": "Billy", "persona": "Ein Fisch."}]},
        },
    )
    aioclient_mock.get(f"{AGENT_URL}/v1/ui/edit", json={"models": {"main": {}}})
    aioclient_mock.put(f"{AGENT_URL}/v1/ui/config", json={})
    n = FIELD_NAMES["en"]
    for on in (False, True):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "characters"})
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "Mira": {n["persona"]: "Trocken.", n["model"]: "main"},
                "Billy": {n["name"]: "Billy", n["persona"]: "Ein Fisch.", n["model"]: "main", n["device_control"]: on},
            },
        )
        await hass.async_block_till_done()
    puts = [c[2] for c in aioclient_mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith("/v1/ui/config")]
    assert puts[0]["characters"] == [
        {"id": "billy", "name": "Billy", "persona": "Ein Fisch.", "model": "", "device_control": False}
    ]
    assert puts[1]["characters"] == [{"id": "billy", "name": "Billy", "persona": "Ein Fisch.", "model": ""}]
