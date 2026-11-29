"""Telegram through Home Assistant's own integration: the adapter."""

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import ServiceCall
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mira.const import DOMAIN

from .conftest import AGENT_URL

STATUS = {"pending_messages": 0, "quiet_mode": False}


def _bot(hass, chat_id=4711, name="anna", title="Anna"):
    """A Telegram bot entry with one allowed chat; its notify entity."""
    bot = MockConfigEntry(
        domain="telegram_bot",
        data={},
        subentries_data=[
            ConfigSubentryData(
                data={"chat_id": chat_id}, subentry_type="allowed_chat_ids", title=title, unique_id=str(chat_id)
            )
        ],
    )
    bot.add_to_hass(hass)
    sub = next(iter(bot.subentries))
    chat = er.async_get(hass).async_get_or_create(
        "notify",
        "telegram_bot",
        f"{bot.entry_id}_{chat_id}",
        config_entry=bot,
        config_subentry_id=sub,
        suggested_object_id=f"telegram_{name}",
    )
    return bot, chat


async def _setup(hass, aioclient_mock, entry, chat_owner=True, status=None):
    """A Telegram bot entry (Mira's) with Anna's chat 4711, Anna's channels
    pointing to it, and Mira loaded."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status or STATUS)
    bot, chat = _bot(hass)
    registry = er.async_get(hass)
    person = registry.async_get_or_create("person", "person", "anna", suggested_object_id="anna")
    if chat_owner:
        registry.async_update_entity_options(person.entity_id, DOMAIN, {"channels": [chat.entity_id]})
    calls: list[ServiceCall] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register("telegram_bot", "send_message", record)
    hass.services.async_register("telegram_bot", "send_chat_action", record)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.data["test_mira_bot"] = bot.entry_id
    return chat.entity_id, calls


def _from(hass, bot=None):
    """The event's bot as telegram_bot names it (Mira's by default)."""
    return {"config_entry_id": bot or hass.data["test_mira_bot"], "id": 1, "username": "mira_bot"}


async def test_tc01_a_persons_chat_talks_to_mira_as_its_notify_entity(hass, aioclient_mock, entry):
    aioclient_mock.post(
        f"{AGENT_URL}/v1/conversation",
        json={
            "text": "Gern.",
            "conversation_id": "notify.telegram_anna",
            "continue_conversation": False,
            "html": ["<b>Gern.</b>"],
        },
    )
    chat, calls = await _setup(hass, aioclient_mock, entry)
    hass.bus.async_fire(
        "telegram_text", {"chat_id": 4711, "text": "Mach das Licht an", "user_id": 1, "bot": _from(hass)}
    )
    await hass.async_block_till_done()

    _, _, sent, _ = next(c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation"))
    assert (
        sent["channel"] == "telegram"
        and sent["person"] == "anna"
        and sent["conversation_id"] == chat == "notify.telegram_anna"
    )
    assert [c.service for c in calls] == ["send_chat_action", "send_message"]
    assert calls[1].data == {"entity_id": chat, "message": "<b>Gern.</b>", "parse_mode": "html"}


async def test_a_chat_of_nobody_is_ignored(hass, aioclient_mock, entry):
    _, calls = await _setup(hass, aioclient_mock, entry, chat_owner=False)
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo", "bot": _from(hass)})
    await hass.async_block_till_done()
    assert not calls
    assert not any(str(c[1]).endswith("/v1/conversation") for c in aioclient_mock.mock_calls)


async def test_tc02_new_conversation_command_resets_the_chats_notify_entity(hass, aioclient_mock, entry):
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation/reset", json={"reset": True})
    chat, calls = await _setup(hass, aioclient_mock, entry)
    hass.bus.async_fire("telegram_command", {"chat_id": 4711, "command": "/neu", "args": [], "bot": _from(hass)})
    await hass.async_block_till_done()
    _, _, sent, _ = next(c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation/reset"))
    assert sent == {"channel": "telegram", "conversation_id": chat}
    assert [c.service for c in calls] == ["send_message"]


# docs/spec/characters.md in miraassist/mira-app, step 12: a bot per character.

LISA = {**STATUS, "characters": [{"id": "lisa", "name": "Lisa", "telegram_bot": "LISA_BOT"}]}


def _lisas_bot(hass, chat_id=4711):
    """Lisa's bot (config entry LISA_BOT) allowing the chat."""
    bot = MockConfigEntry(
        domain="telegram_bot",
        entry_id="LISA_BOT",
        data={},
        subentries_data=[
            ConfigSubentryData(
                data={"chat_id": chat_id}, subentry_type="allowed_chat_ids", title="Anna", unique_id=str(chat_id)
            )
        ],
    )
    bot.add_to_hass(hass)
    return (
        er.async_get(hass)
        .async_get_or_create(
            "notify",
            "telegram_bot",
            f"lisa_{chat_id}",
            config_entry=bot,
            config_subentry_id=next(iter(bot.subentries)),
            suggested_object_id="lisa_anna",
        )
        .entity_id
    )


def _turns(aioclient_mock):
    return [c[2] for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation")]


async def test_cr32_a_message_to_a_characters_bot_is_that_characters_turn(hass, aioclient_mock, entry):
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation", json={"text": "Hallo, ich bin Lisa."})
    lisa = _lisas_bot(hass)
    _, calls = await _setup(hass, aioclient_mock, entry, status=LISA)
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Wer bist du?", "bot": _from(hass, "LISA_BOT")})
    await hass.async_block_till_done()
    [sent] = _turns(aioclient_mock)
    assert sent["character"] == "lisa" and sent["person"] == "anna" and sent["conversation_id"] == lisa
    assert [(c.service, c.data["entity_id"]) for c in calls] == [("send_chat_action", lisa), ("send_message", lisa)]


async def test_cr33_two_bots_with_the_same_chat_id_do_not_overwrite_each_other(hass, aioclient_mock, entry):
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation", json={"text": "Ja."})
    lisa = _lisas_bot(hass)
    mira, calls = await _setup(hass, aioclient_mock, entry, status=LISA)
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo Mira", "bot": _from(hass)})
    await hass.async_block_till_done()
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo Lisa", "bot": _from(hass, "LISA_BOT")})
    await hass.async_block_till_done()
    first, second = _turns(aioclient_mock)
    assert "character" not in first and first["conversation_id"] == mira
    assert second["character"] == "lisa" and second["conversation_id"] == lisa
    assert [c.data["entity_id"] for c in calls if c.service == "send_message"] == [mira, lisa]
    # "/neu" in Lisa's chat starts Lisa's chat afresh, not Mira's.
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation/reset", json={"reset": True})
    hass.bus.async_fire("telegram_command", {"chat_id": 4711, "command": "/neu", "bot": _from(hass, "LISA_BOT")})
    await hass.async_block_till_done()
    _, _, reset, _ = next(c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation/reset"))
    assert reset == {"channel": "telegram", "conversation_id": lisa}


async def test_cr34_a_chat_not_allowed_in_the_events_bot_runs_no_turn(hass, aioclient_mock, entry, caplog):
    _lisas_bot(hass, chat_id=999)
    _, calls = await _setup(hass, aioclient_mock, entry, status=LISA)
    bot = {**_from(hass, "LISA_BOT"), "username": "lisa_bot"}
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo", "bot": bot})
    await hass.async_block_till_done()
    assert not calls and not _turns(aioclient_mock)
    assert "Telegram chat 4711 is not allowed in the bot lisa_bot (LISA_BOT)" in caplog.text


async def test_a_bot_no_character_names_is_miras(hass, aioclient_mock, entry):
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation", json={"text": "Ja."})
    lisa = _lisas_bot(hass)
    await _setup(hass, aioclient_mock, entry)  # the status names no character
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo", "bot": _from(hass, "LISA_BOT")})
    await hass.async_block_till_done()
    [sent] = _turns(aioclient_mock)
    assert "character" not in sent and sent["conversation_id"] == lisa


async def test_an_event_without_its_bot_runs_no_turn(hass, aioclient_mock, entry, caplog):
    _, calls = await _setup(hass, aioclient_mock, entry)
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": "Hallo"})
    await hass.async_block_till_done()
    assert not calls and not _turns(aioclient_mock)
    assert "Telegram telegram_text of chat 4711 names no bot" in caplog.text
