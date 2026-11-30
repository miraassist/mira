"""Writing on Telegram while the answer is written (docs/spec/telegram-streaming.md
in miraassist/mira-app): drafts, parts, the end, Telegram's flood control."""

import asyncio
import logging
from datetime import timedelta

from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mira import telegram

from .conftest import AGENT_URL
from .test_telegram import _from, _setup

NDJSON = {"Content-Type": "application/x-ndjson"}
LAST = '{"text":"Es war einmal.","conversation_id":"x","continue_conversation":false,"html":["<b>Es war einmal.</b>"]}'


class RetryAfter(Exception):
    """Telegram's flood control as python-telegram-bot raises it."""

    def __init__(self, seconds):
        super().__init__(f"Flood control exceeded. Retry in {seconds} seconds")
        self.retry_after = seconds


def flood(seconds):
    """Home Assistant's error for it: raised from Telegram's RetryAfter."""
    try:
        raise RetryAfter(seconds)
    except RetryAfter as cause:
        try:
            raise HomeAssistantError(f"Action failed. {cause}") from cause
        except HomeAssistantError as err:
            return err


def drafts_service(hass, fail=None):
    """send_message_draft recorded; fail(call_number) gives an error to raise."""
    calls: list[ServiceCall] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)
        if fail and (err := fail(len(calls))):
            raise err

    hass.services.async_register("telegram_bot", "send_message_draft", record)
    return calls


async def _turn(hass, aioclient_mock, entry, body):
    """A Telegram turn whose service answers with these lines."""
    aioclient_mock.post(f"{AGENT_URL}/v1/conversation", text=body, headers=NDJSON)
    chat, calls = await _setup(hass, aioclient_mock, entry)
    return chat, calls


def _say(hass, text="Erzähl"):
    hass.bus.async_fire("telegram_text", {"chat_id": 4711, "text": text, "user_id": 1, "bot": _from(hass)})


async def test_tg04_the_integration_sends_drafts_one_at_a_time(hass):
    """Three drafts while the first call is on its way: the first and, when it
    returned, the newest; one draft_id, the chat's entity, html."""
    release = asyncio.Event()
    calls: list[ServiceCall] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)
        if len(calls) == 1:
            await release.wait()

    hass.services.async_register("telegram_bot", "send_message_draft", record)
    drafts = telegram._Drafts(hass, "notify.telegram_anna")
    drafts.offer("Es war")
    await asyncio.sleep(0)  # the first call is on its way
    drafts.offer("Es war einmal.")
    drafts.offer("Es war einmal. Ein Bär.")
    release.set()
    await drafts.task
    assert [c.data["message"] for c in calls] == ["Es war", "Es war einmal. Ein Bär."]
    assert {(c.data["entity_id"], c.data["draft_id"], c.data["parse_mode"]) for c in calls} == {
        ("notify.telegram_anna", drafts.draft_id, "html")
    }


async def test_tg05_the_finished_answer_replaces_the_draft(hass, aioclient_mock, entry):
    """A part line is sent when it comes; at the end only the part not sent yet."""
    drafts_service(hass)
    _, calls = await _turn(
        hass,
        aioclient_mock,
        entry,
        '{"draft":"<b>Teil 1</b> wächst"}\n{"part":"<b>Teil 1</b>"}\n{"draft":"Teil 2 wächst"}\n'
        '{"text":"x","conversation_id":"x","continue_conversation":false,"html":["<b>Teil 1</b>","Teil 2"]}\n',
    )
    _say(hass)
    await hass.async_block_till_done()
    sent = [c.data["message"] for c in calls if c.service == "send_message"]
    assert sent == ["<b>Teil 1</b>", "Teil 2"]
    assert all(c.data["parse_mode"] == "html" for c in calls if c.service == "send_message")


async def test_tg06_a_failed_draft_ends_the_drafts_not_the_answer(hass, caplog):
    """Any other error: a log line naming the chat, no more drafts; the answer follows."""
    calls = drafts_service(hass, fail=lambda n: HomeAssistantError("Bad Request: message is too long"))
    drafts = telegram._Drafts(hass, "notify.telegram_anna")
    with caplog.at_level(logging.WARNING):
        drafts.offer("Es war einmal.")
        await drafts.task
        drafts.offer("Es war einmal. Ein Bär.")
        await drafts.close()
    assert len(calls) == 1
    assert "notify.telegram_anna" in caplog.text and "no more drafts" in caplog.text


async def test_tg06_the_answer_follows_a_failed_draft(hass, aioclient_mock, entry):
    drafts_service(hass, fail=lambda n: HomeAssistantError("Bad Request"))
    _, calls = await _turn(hass, aioclient_mock, entry, '{"draft":"Es war einmal."}\n' + LAST + "\n")
    _say(hass)
    await hass.async_block_till_done()
    assert [c.data["message"] for c in calls if c.service == "send_message"] == ["<b>Es war einmal.</b>"]


async def test_tg07_an_older_service_answers_whole(hass, aioclient_mock, entry):
    """No stream for Telegram: the answer as today, no draft; asked with stream and channel."""
    draft_calls = drafts_service(hass)
    aioclient_mock.post(
        f"{AGENT_URL}/v1/conversation",
        json={"text": "Gern.", "conversation_id": "x", "continue_conversation": False, "html": ["<b>Gern.</b>"]},
    )
    _, calls = await _setup(hass, aioclient_mock, entry)
    _say(hass)
    await hass.async_block_till_done()
    assert not draft_calls
    assert [c.data["message"] for c in calls if c.service == "send_message"] == ["<b>Gern.</b>"]
    _, _, asked, _ = next(c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/conversation"))
    assert asked["stream"] is True and asked["channel"] == "telegram" and asked["person"] == "anna"


async def test_tg08_the_service_fails_after_the_first_draft(hass, aioclient_mock, entry):
    """An error line after a draft: the error text as a message."""
    draft_calls = drafts_service(hass)
    _, calls = await _turn(
        hass, aioclient_mock, entry, '{"draft":"Es war einmal."}\n{"error":"the service could not answer"}\n'
    )
    _say(hass)
    await hass.async_block_till_done()
    assert len(draft_calls) == 1
    sent = [c.data for c in calls if c.service == "send_message"]
    assert len(sent) == 1 and "parse_mode" not in sent[0] and sent[0]["message"]


class Waits:
    """telegram._sleep replaced: each wait asked for comes to the test with
    its own release, and ends when the test sets it (no clock in these tests)."""

    def __init__(self):
        self.asked: list[float] = []
        self.waiting: asyncio.Queue[asyncio.Event] = asyncio.Queue()

    async def __call__(self, hass, seconds, wake=None):
        self.asked.append(seconds)
        release = asyncio.Event()
        self.waiting.put_nowait(release)
        await release.wait()

    async def next(self) -> asyncio.Event:
        return await self.waiting.get()


async def test_tg09_flood_control_pauses_the_drafts_for_its_wait(hass, caplog, monkeypatch):
    """Refused with 3 seconds: no draft until they are over, then the newest."""
    waits = Waits()
    monkeypatch.setattr(telegram, "_sleep", waits)
    calls = drafts_service(hass, fail=lambda n: flood(3) if n == 1 else None)
    drafts = telegram._Drafts(hass, "notify.telegram_anna")
    with caplog.at_level(logging.INFO):
        drafts.offer("Es war einmal.")
        release = await waits.next()
        drafts.offer("Es war einmal. Ein Bär.")
        assert len(calls) == 1 and waits.asked == [3.0]
        release.set()
        await drafts.task
    assert [c.data["message"] for c in calls] == ["Es war einmal.", "Es war einmal. Ein Bär."]
    assert "flood control" in caplog.text and "notify.telegram_anna" in caplog.text


async def test_tg10_a_message_refused_by_flood_control_is_sent_again(hass, caplog, monkeypatch):
    """Sent again after the wait; given up after three refusals; another error not again."""
    waits = Waits()
    monkeypatch.setattr(telegram, "_sleep", waits)
    calls: list[ServiceCall] = []
    errors: list[Exception | None] = []

    async def record(call: ServiceCall) -> None:
        calls.append(call)
        if errors and (err := errors.pop(0)):
            raise err

    hass.services.async_register("telegram_bot", "send_message", record)
    data = {"entity_id": "notify.telegram_anna", "message": "Fertig.", "parse_mode": "html"}

    errors[:] = [flood(2), None]
    task = hass.async_create_task(telegram._send(hass, data))
    release = await waits.next()
    assert len(calls) == 1 and waits.asked == [2.0]
    release.set()
    await task
    assert len(calls) == 2

    calls.clear()
    errors[:] = [flood(1), flood(1), flood(1), flood(1)]
    with caplog.at_level(logging.WARNING):
        task = hass.async_create_task(telegram._send(hass, data))
        for _ in range(3):
            (await waits.next()).set()
        await task
    assert len(calls) == 4 and "failed" in caplog.text

    calls.clear()
    errors[:] = [HomeAssistantError("Bad Request: chat not found")]
    await telegram._send(hass, data)
    assert len(calls) == 1


async def test_the_wait_ends_on_home_assistants_clock(hass):
    """telegram._sleep waits on Home Assistant's clock, and its wake ends it early."""
    # Untracked tasks: block_till_done would wait for them.
    task = asyncio.get_running_loop().create_task(telegram._sleep(hass, 3))
    await asyncio.sleep(0)  # the timer is set
    assert not task.done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3.1))
    await task
    wake = asyncio.Event()
    task = asyncio.get_running_loop().create_task(telegram._sleep(hass, 60, wake))
    await asyncio.sleep(0)
    wake.set()
    await task
