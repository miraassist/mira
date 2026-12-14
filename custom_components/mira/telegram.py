"""Telegram as a conversation channel, through Home Assistant's own Telegram
integration (telegram_bot), see docs/spec/channels.md.

Mira runs no bot of her own. This adapter is the only place that knows
HA's Telegram events and actions:
- in: a `telegram_text` event from a chat that belongs to a person (one of
  their channels is that chat's notify entity) becomes a turn for Mira,
  channel "telegram", the chat's notify entity as conversation (so the
  service finds the chat's history from a delivery over that entity too,
  docs/spec/telegram-history.md, decision 4);
- out: Mira's answer goes back to that chat with `telegram_bot.send_message`
  (Telegram HTML), "typing …" shows while she thinks; while she writes, the
  answer grows in a draft (`telegram_bot.send_message_draft`, one at a time,
  the newest), a complete part of a long answer is sent at once, and the
  finished answer replaces the draft (docs/spec/telegram-streaming.md in
  miraassist/mira-app). Telegram's flood control is kept: its wait pauses
  the drafts and delays a message (decisions 6 and 9).
Chats that belong to no person are ignored: HA's list of allowed chats plus
the person's channels decide who talks to Mira.

A character with a bot of its own (docs/spec/characters.md, "A character on
Telegram", in miraassist/mira-app): the event names its bot's config entry;
the turn is that character's, and the answer goes through that bot's notify
entity for the chat. The person is found by the chat's id, which is the
same in every bot (decision 19).
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from typing import Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .api import AgentReply, Draft, MiraError, Part
from .const import ERROR_TEXT
from .managed import person_key, person_settings

_LOGGER = logging.getLogger(__name__)

TELEGRAM = "telegram_bot"
EVENT_TEXT = "telegram_text"
EVENT_COMMAND = "telegram_command"
# Commands that start a new conversation.
NEW = ("/neu", "/new", "/start")
NEW_TEXT = {
    "de": "Okay, neues Gespräch.",
    "en": "Okay, new conversation.",
    "it": "Va bene, nuova conversazione.",
}
# Answers over Telegram may take longer than at a satellite: nobody waits
# with a microphone open, and web searches are common here.
TIMEOUT = 120
# A message refused by Telegram's flood control is sent again at most this
# often, each after the wait Telegram names (decision 9).
FLOOD_TRIES = 3
# Each turn's draft has its own id; one that differs from the last turn's.
_draft_ids = itertools.count(int(time.time()) % 1_000_000 + 1)


def _retry_after(err: Exception) -> float | None:
    """The wait Telegram's flood control names, when that is why Home
    Assistant's call failed: telegram_bot raises its error from Telegram's
    RetryAfter, which carries it (seconds or a timedelta); None otherwise."""
    wait = getattr(err.__cause__, "retry_after", None)
    if wait is None:
        return None
    seconds = wait.total_seconds() if hasattr(wait, "total_seconds") else wait
    try:
        return max(float(seconds), 0.0)
    except TypeError, ValueError:
        return None


async def _sleep(hass: HomeAssistant, seconds: float, wake: asyncio.Event | None = None) -> None:
    """Wait the time Telegram named, on Home Assistant's clock (a test moves
    it); wake ends it early."""
    done = wake or asyncio.Event()

    @callback
    def over(_now: Any) -> None:
        # A callback, so it runs on the loop: a plain function would run in
        # the executor, where setting the event wakes nobody.
        done.set()

    cancel = async_call_later(hass, seconds, over)
    try:
        await done.wait()
    finally:
        cancel()


async def _send(hass: HomeAssistant, data: dict[str, Any]) -> None:
    """send_message; refused by the flood control, sent again after the wait
    it names, at most FLOOD_TRIES times (decision 9). Any other error, and the
    last refusal, is a warning: a failed send must not end the listener."""
    for attempt in range(FLOOD_TRIES + 1):
        try:
            await hass.services.async_call(TELEGRAM, "send_message", data, blocking=True)
            return
        except Exception as err:  # noqa: BLE001 - a failed send must not end the listener
            wait = _retry_after(err) if isinstance(err, HomeAssistantError) else None
            if wait is None or attempt == FLOOD_TRIES:
                _LOGGER.warning("telegram_bot.send_message to %s failed: %s", data.get("entity_id"), err)
                return
            _LOGGER.info(
                "telegram_bot.send_message to %s: flood control, sent again in %.0f s (try %d of %d)",
                data.get("entity_id"),
                wait,
                attempt + 1,
                FLOOD_TRIES,
            )
            await _sleep(hass, wait)


class _Drafts:
    """The draft of one turn (decisions 3 and 6): one call at a time, then
    the newest text; Telegram's flood control pauses it for the wait it
    names; any other error ends the drafts of this turn."""

    def __init__(self, hass: HomeAssistant, entity: str) -> None:
        self.hass = hass
        self.entity = entity
        self.draft_id = next(_draft_ids)
        self.newest: str | None = None
        self.stopped = False
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None

    def offer(self, html: str) -> None:
        if self.stopped:
            return
        self.newest = html
        if self.task is None or self.task.done():
            self.task = self.hass.async_create_background_task(self._run(), "mira telegram draft")

    async def _run(self) -> None:
        while self.newest is not None and not self.stopped:
            html, self.newest = self.newest, None
            data = {"entity_id": self.entity, "draft_id": self.draft_id, "message": html, "parse_mode": "html"}
            try:
                await self.hass.services.async_call(TELEGRAM, "send_message_draft", data, blocking=True)
            except Exception as err:  # noqa: BLE001 - a draft must not end the turn
                wait = _retry_after(err) if isinstance(err, HomeAssistantError) else None
                if wait is None:
                    _LOGGER.warning(
                        "telegram_bot.send_message_draft to %s failed; no more drafts this turn: %s", self.entity, err
                    )
                    self.stopped = True
                    return
                _LOGGER.info(
                    "telegram_bot.send_message_draft to %s: flood control, drafts wait %.0f s", self.entity, wait
                )
                if self.newest is None:
                    self.newest = html
                await _sleep(self.hass, wait, self.wake)

    async def close(self) -> None:
        """No more drafts; waits for a call on its way, so no draft comes
        after the message that replaces it."""
        self.stopped = True
        self.wake.set()
        if self.task is not None:
            await self.task


def _chat_id(hass: HomeAssistant, entity: er.RegistryEntry) -> int | None:
    """The chat id of a Telegram notify entity (its subentry's), or None."""
    if entity.platform != TELEGRAM or not entity.config_subentry_id:
        return None
    bot = hass.config_entries.async_get_entry(entity.config_entry_id or "")
    chat = bot.subentries.get(entity.config_subentry_id) if bot else None
    if chat is None or "chat_id" not in chat.data:
        return None
    try:
        return int(chat.data["chat_id"])
    except TypeError, ValueError:
        return None


def persons_of_chats(hass: HomeAssistant) -> dict[int, str]:
    """Telegram chat id -> person key, for the chats among the persons'
    channels, of any bot: a private chat's id is the user's id in every bot
    (docs/spec/characters.md, decision 19)."""
    registry = er.async_get(hass)
    out: dict[int, str] = {}
    for person, settings in person_settings(hass).items():
        for channel in settings.get("channels") or []:
            entity = registry.async_get(channel)
            chat = _chat_id(hass, entity) if entity else None
            if chat is not None:
                out[chat] = person_key(hass, person)
    return out


def notify_of_chat(hass: HomeAssistant, bot: str, chat: int) -> str | None:
    """The notify entity of the bot's config entry for the chat (the chat's
    subentry there), or None when the chat is not allowed in that bot."""
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, bot):
        if entity.domain == "notify" and _chat_id(hass, entity) == chat:
            return entity.entity_id
    return None


def character_of_bot(entry: Any, bot: str) -> str:
    """The character whose telegram_bot is the bot's config entry; "" for
    Mira (a bot no character names, or an older service)."""
    data = entry.runtime_data.coordinator.data
    chars = data.get("characters") if isinstance(data, dict) else None
    for c in chars if isinstance(chars, list) else []:
        if isinstance(c, dict) and c.get("id") and c.get("telegram_bot") == bot:
            return str(c["id"])
    return ""


def _target(hass: HomeAssistant, event: Event) -> tuple[str, str, str] | None:
    """(person, the notify entity of the event's bot for the chat, the bot's
    config entry) of an event, or None when no turn is run."""
    chat = event.data.get("chat_id")
    bot = event.data.get("bot")
    bot_entry = bot.get("config_entry_id") if isinstance(bot, dict) else None
    try:
        chat = int(chat)
    except TypeError, ValueError:
        _LOGGER.warning("Telegram %s with a chat id that is no number (%r); ignored", event.event_type, chat)
        return None
    person = persons_of_chats(hass).get(chat)
    if person is None:
        _LOGGER.debug("Telegram chat %s belongs to no person; ignored", chat)
        return None
    if not isinstance(bot_entry, str) or not bot_entry:
        _LOGGER.warning("Telegram %s of chat %s names no bot (%r); ignored", event.event_type, chat, bot)
        return None
    notify_entity = notify_of_chat(hass, bot_entry, chat)
    if notify_entity is None:
        _LOGGER.warning(
            "Telegram chat %s is not allowed in the bot %s (%s); no turn. Allow it in the bot's settings",
            chat,
            bot.get("username") or bot_entry,
            bot_entry,
        )
        return None
    return person, notify_entity, bot_entry


@callback
def async_setup_telegram(hass: HomeAssistant, entry: Any) -> CALLBACK_TYPE:
    """Listen to Telegram for the loaded Mira entry; returns the unsubscribe."""

    async def on_text(event: Event) -> None:
        text = (event.data.get("text") or "").strip()
        if not text or event.data.get("chat_id") is None:
            return
        target = _target(hass, event)
        if target is None:
            return
        person, notify_entity, bot = target
        await _call(hass, "send_chat_action", {"entity_id": notify_entity, "chat_action": "typing"})
        drafts = _Drafts(hass, notify_entity)
        sent: list[str] = []
        reply: AgentReply | None = None
        try:
            async for item in entry.runtime_data.client.converse_stream(
                text=text,
                # The chat's notify entity names its history
                # (docs/spec/telegram-history.md, decision 4).
                conversation_id=notify_entity,
                device_id=None,
                # Telegram has no Assist pipeline: the service takes the
                # language the person last spoke (docs/spec/language.md).
                language="",
                agent_id="",
                extra_system_prompt=None,
                timeout=TIMEOUT,
                channel="telegram",
                person=person,
                # The character whose bot it is (docs/spec/characters.md,
                # decision 18); "" is Mira.
                character=character_of_bot(entry, bot),
            ):
                if isinstance(item, Draft):
                    drafts.offer(item.html)
                elif isinstance(item, Part):
                    # A complete part stands above the draft: the draft
                    # waits, then grows below it (decision 4).
                    await drafts.close()
                    await _send(hass, {"entity_id": notify_entity, "message": item.html, "parse_mode": "html"})
                    sent.append(item.html)
                    drafts = _Drafts(hass, notify_entity)
                elif isinstance(item, AgentReply):
                    reply = item
            if reply is None:
                raise MiraError("the answer ended without its last line")
            parts, mode = reply.html or [reply.text], "html"
        except MiraError as err:
            _LOGGER.warning("Mira service did not answer on Telegram: %s", err)
            lang = (hass.config.language or "en").split("-")[0]
            parts, mode = [ERROR_TEXT.get(lang, ERROR_TEXT["en"])], None
        await drafts.close()
        for part in parts:
            # A part sent while the answer was written is not sent again.
            if part in sent:
                sent.remove(part)
                continue
            data = {"entity_id": notify_entity, "message": part}
            if mode:
                data["parse_mode"] = mode
            await _send(hass, data)

    async def on_command(event: Event) -> None:
        command = str(event.data.get("command") or "").split("@", 1)[0].lower()
        if command not in NEW or event.data.get("chat_id") is None:
            return
        target = _target(hass, event)
        if target is None:
            return
        try:
            await entry.runtime_data.client.reset_conversation("telegram", target[1])
        except MiraError as err:
            _LOGGER.warning("Mira service could not start a new conversation: %s", err)
            return
        lang = (hass.config.language or "en").split("-")[0]
        await _call(hass, "send_message", {"entity_id": target[1], "message": NEW_TEXT.get(lang, NEW_TEXT["en"])})

    unsubscribe = [hass.bus.async_listen(EVENT_TEXT, on_text), hass.bus.async_listen(EVENT_COMMAND, on_command)]

    @callback
    def stop() -> None:
        for unsub in unsubscribe:
            unsub()

    return stop


async def _call(hass: HomeAssistant, service: str, data: dict[str, Any]) -> None:
    try:
        await hass.services.async_call(TELEGRAM, service, data, blocking=True)
    except Exception as err:  # noqa: BLE001 - a failed send must not end the listener
        _LOGGER.warning("telegram_bot.%s failed: %s", service, err)
