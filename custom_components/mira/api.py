"""HTTP client for the Mira service."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from .const import VERSION
from .signing import FOR_AUTOMATION, FOR_INTEGRATION, HEADER_CALL, Signer

_LOGGER = logging.getLogger(__name__)


def _minutes(value: Any) -> int | None:
    """The minutes of a duration the service writes like "10m", "1h30m" or "0s"."""
    parts = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", str(value or ""))
    if not parts or not any(parts.groups()):
        return None
    hours, minutes, seconds = (int(p or 0) for p in parts.groups())
    return hours * 60 + minutes + seconds // 60


@dataclass
class Draft:
    """A Telegram turn's part being written, as Telegram's HTML: sent as a
    draft that grows (docs/spec/telegram-streaming.md in miraassist/mira-app)."""

    html: str


@dataclass
class Part:
    """A complete part of a long Telegram answer, as Telegram's HTML: sent as
    a message at once (docs/spec/telegram-streaming.md, decision 4)."""

    html: str


@dataclass
class ToolCallPart:
    """A tool call of the service's turn, as it starts (result None) or ended."""

    id: str
    name: str
    arguments: str = ""
    result: str | None = None


class MiraError(Exception):
    """The service could not be reached or answered with an error."""

    # Whether the same request may succeed later: the service not reached, or
    # a 5xx or 429 (docs/spec/retry.md); set where it is raised.
    retryable = False


def _transient(error: MiraError) -> MiraError:
    error.retryable = True
    return error


class MiraAuthError(MiraError):
    """The service rejected the token."""


class MiraBadCode(MiraError):
    """The pairing code is wrong, used up or expired."""


class MiraNotFound(MiraError):
    """The service does not have that path: an older service than this
    integration (docs/spec/versions.md)."""


class MiraInvalidConfig(MiraError):
    """The service refused a config change; the message says why. For the
    model, reason is one of unreachable, bad_key, no_model, no_tools,
    server_error."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


@dataclass
class AgentReply:
    """The service's answer to one turn."""

    text: str
    conversation_id: str
    continue_conversation: bool
    # For Telegram: the answer as Telegram HTML, split into messages.
    html: list[str] | None = None


def proof(token: str, nonce: str) -> str:
    """What a service with this token answers to the nonce, as
    internal/setup.Proof computes it."""
    return hmac.new(token.encode(), f"mira-prove:{nonce}".encode(), hashlib.sha256).hexdigest()


def rejoin_key(token: str) -> str:
    """What the Home Assistant that let go of a service shows to pair again
    without a code, as internal/setup.RejoinKey computes it."""
    return hmac.new(token.encode(), b"mira-rejoin", hashlib.sha256).hexdigest()


def _reply(data: dict[str, Any], conversation_id: str | None) -> AgentReply:
    """The service's answer to one turn, from its JSON."""
    return AgentReply(
        text=str(data.get("text", "")),
        conversation_id=str(data.get("conversation_id") or conversation_id or ""),
        continue_conversation=bool(data.get("continue_conversation", False)),
        html=[str(p) for p in data.get("html") or []] or None,
    )


class MiraClient:
    """Talks to the service's /v1 API. The integration never does more than this."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str, signer: Signer | None = None) -> None:
        self._session = session
        self._url = url.rstrip("/")
        # Signs every call (mira-app docs/spec/permissions.md); none before
        # the pairing, when there is no key yet.
        self._signer = signer
        # The integration's version with every request: a newer service asks
        # Home Assistant to look for the integration's update at once
        # (docs/spec/versions.md, Both updates offered together).
        self._headers = {"Authorization": f"Bearer {token}", "X-Mira-Integration": VERSION}

    async def _request_for(self, on_behalf: dict[str, Any] | None, *args: Any, **kwargs: Any) -> Any:
        """_request for a call made for someone (a user, a satellite, an automation)."""
        return await self._request(*args, on_behalf=on_behalf, **kwargs)

    def _json_bytes(self, value: Any) -> bytes:
        """The bytes aiohttp sends for json=value with this session."""
        dumps = getattr(self._session, "_json_serialize", None) or json.dumps
        out = dumps(value)
        return out.encode() if isinstance(out, str) else out

    def _call_headers(
        self, method: str, path: str, body: bytes, on_behalf: dict[str, Any] | None, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        """The headers of one call: the token, and the signed call's JWT for
        exactly this method, path and body, naming whom it is for (an
        automation when the caller names no one)."""
        headers = {**self._headers, **(extra or {})}
        if self._signer is not None:
            headers[HEADER_CALL] = self._signer.jwt(method, path, body, on_behalf or FOR_AUTOMATION)
        return headers

    async def _request(
        self, method: str, path: str, timeout: float, *, on_behalf: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        # The JWT's hash is over the bytes the session sends: its own JSON
        # serialiser (Home Assistant's), as aiohttp uses it for json=.
        body = self._json_bytes(kwargs["json"]) if "json" in kwargs else b""
        try:
            async with self._session.request(
                method,
                self._url + path,
                headers=self._call_headers(method, path, body, on_behalf),
                timeout=aiohttp.ClientTimeout(total=timeout),
                **kwargs,
            ) as resp:
                if resp.status == 401:
                    raise MiraAuthError("token rejected")
                if resp.status == 403 and path == "/v1/pair":
                    raise MiraBadCode("wrong or expired code")
                if resp.status == 422:
                    body = await resp.json(content_type=None) or {}
                    raise MiraInvalidConfig(str(body.get("error", "invalid config")), str(body.get("reason", "")))
                if resp.status >= 400:
                    # The service says why; the user reads it in the automation's trace.
                    reason = ""
                    try:
                        body = await resp.json(content_type=None)
                        if isinstance(body, dict) and body.get("error"):
                            reason = f": {body['error']}"
                    except ValueError, aiohttp.ContentTypeError:
                        pass
                    error = MiraNotFound if resp.status == 404 else MiraError
                    refused = error(f"{method} {path}: HTTP {resp.status}{reason}")
                    if resp.status >= 500 or resp.status == 429:
                        _transient(refused)
                    raise refused
                return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise _transient(MiraError(f"{method} {path}: {err!r}")) from err

    async def pairing(self) -> dict[str, Any]:
        """Open: the service's id, and whether it waits for a code or a setup.
        A service from before pairing has no such route (MiraError)."""
        return await self._request("GET", "/v1/pair", 10)

    async def prove(self, nonce: str) -> str:
        """Open: the service's answer to a nonce, an HMAC under its token
        (proof()). A service before 0.11.0 has no such route."""
        body = await self._request("POST", "/v1/prove", 10, json={"nonce": nonce})
        return str(body["proof"])

    async def pair(
        self,
        code: str,
        ha_url: str,
        ha_token: str,
        llm: dict[str, Any] | None,
        rejoin: str = "",
        public_key: str = "",
    ) -> str:
        """Pair and set up in one step: the service keeps Home Assistant's
        access and the model, hands out its token and starts anew. The
        first time, while the service was never paired, without a code; the
        Home Assistant that let go of it with the rejoin key instead."""
        payload: dict[str, Any] = {"code": code, "ha_url": ha_url, "ha_token": ha_token, "llm": llm}
        if rejoin:
            payload["rejoin"] = rejoin
        # The integration's key for its signed calls (mira-app
        # docs/spec/permissions.md, decision 7); an older service ignores it.
        if public_key:
            payload["public_key"] = public_key
        body = await self._request("POST", "/v1/pair", 30, on_behalf=FOR_INTEGRATION, json=payload)
        return str(body["token"])

    async def probe(self, llm: dict[str, Any]) -> None:
        """A trial request to the model, through the service (a local model
        may have to load first, hence the long wait)."""
        await self._request("POST", "/v1/setup/probe", 200, on_behalf=FOR_INTEGRATION, json={"llm": llm})

    async def providers(self) -> dict[str, tuple[str, str]]:
        """The cloud providers the service knows: key → (name, address). An
        agent older than the list (before 0.8.0) knows none: then only a
        model of one's own can be set up."""
        try:
            body = await self._request("GET", "/v1/setup/providers", 10, on_behalf=FOR_INTEGRATION)
        except MiraNotFound:
            return {}
        return {str(p["key"]): (str(p["name"]), str(p["base_url"])) for p in body.get("providers") or []}

    async def models(self, base_url: str, api_key: str) -> list[str]:
        """The models a model server offers, asked through the service."""
        body = await self._request(
            "POST", "/v1/setup/models", 20, on_behalf=FOR_INTEGRATION, json={"base_url": base_url, "api_key": api_key}
        )
        return list(body.get("models") or [])

    async def cleanup(self) -> dict[str, Any]:
        """The service deletes its automations, skill scripts and blueprints
        in Home Assistant (docs/spec/removal.md); bounded at 120 s, as it
        grows with the automations. A service before it: MiraNotFound."""
        return await self._request("POST", "/v1/cleanup", 120, on_behalf=FOR_INTEGRATION)

    async def unpair(self) -> None:
        """Home Assistant lets go of the service: it makes a new token and
        waits to be paired again."""
        await self._request("POST", "/v1/unpair", 10, on_behalf=FOR_INTEGRATION)

    async def setup(self, ha_url: str | None, ha_token: str | None, llm: dict[str, Any] | None) -> None:
        """Hand the service Home Assistant's access and the model; it tries
        the model with a real request first (a local one may have to load,
        hence the long wait), and starts anew afterwards."""
        body: dict[str, Any] = {}
        if ha_url and ha_token:
            body["ha_url"], body["ha_token"] = ha_url, ha_token
        if llm:
            body["llm"] = llm
        await self._request("POST", "/v1/setup", 200, on_behalf=FOR_INTEGRATION, json=body)

    async def reset_conversation(
        self, channel: str, conversation_id: str, on_behalf: dict[str, Any] | None = None
    ) -> None:
        """Start the conversation afresh ("/neu" on Telegram)."""
        await self._request_for(
            on_behalf,
            "POST",
            "/v1/conversation/reset",
            10,
            json={"channel": channel, "conversation_id": conversation_id},
        )

    async def backup(self) -> bytes:
        """Mira's snapshot for Home Assistant's backup (docs/spec/backup.md):
        one tar.gz of a few MB, read whole."""
        try:
            async with self._session.get(
                self._url + "/v1/backup",
                headers=self._call_headers("GET", "/v1/backup", b"", FOR_INTEGRATION),
                timeout=aiohttp.ClientTimeout(total=120),
            ) as resp:
                if resp.status == 401:
                    raise MiraAuthError("token rejected")
                if resp.status == 404:
                    raise MiraNotFound("GET /v1/backup: HTTP 404")
                if resp.status >= 400:
                    raise MiraError(f"GET /v1/backup: HTTP {resp.status}")
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MiraError(f"GET /v1/backup: {err!r}") from err

    async def restore(self, archive: bytes) -> dict[str, Any]:
        """Sends a snapshot back to Mira (docs/spec/backup.md); she checks it,
        puts it in place and starts anew. A refused one raises MiraError
        with Mira's reason, and nothing was changed."""
        try:
            async with self._session.post(
                self._url + "/v1/restore",
                data=archive,
                headers=self._call_headers(
                    "POST", "/v1/restore", archive, FOR_INTEGRATION, {"Content-Type": "application/gzip"}
                ),
                timeout=aiohttp.ClientTimeout(total=300),
            ) as resp:
                if resp.status == 401:
                    raise MiraAuthError("token rejected")
                body: Any = {}
                try:
                    body = await resp.json(content_type=None)
                except ValueError, aiohttp.ContentTypeError:
                    # docs/spec/fallbacks.md, row 36.
                    _LOGGER.warning(
                        "Mira answered the restore with HTTP %s and a body that is no JSON",
                        resp.status,
                    )
                if resp.status >= 400:
                    reason = body.get("error") if isinstance(body, dict) else None
                    raise MiraError(str(reason or f"HTTP {resp.status}"))
                return body if isinstance(body, dict) else {}
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MiraError(f"POST /v1/restore: {err!r}") from err

    async def health(self) -> dict[str, Any]:
        """Check the connection and the token."""
        return await self._request("GET", "/v1/health", 10, on_behalf=FOR_INTEGRATION)

    async def converse(
        self,
        text: str,
        conversation_id: str | None,
        device_id: str | None,
        language: str,
        agent_id: str,
        extra_system_prompt: str | None,
        timeout: float,
        user_id: str | None = None,
        channel: str = "voice",
        person: str = "",
        character: str = "",
        on_behalf: dict[str, Any] | None = None,
    ) -> AgentReply:
        """Forward one user message and return the service's answer."""
        body = {
            "text": text,
            "conversation_id": conversation_id or "",
            "device_id": device_id or "",
            "language": language,
            "agent_id": agent_id,
            "extra_system_prompt": extra_system_prompt or "",
            "user_id": user_id or "",
            "channel": channel,
            "person": person,
        }
        # The character whose turn it is (docs/spec/characters.md in
        # miraassist/mira-app); none for Mira, and an older service ignores it.
        if character:
            body["character"] = character
        data = await self._request("POST", "/v1/conversation", timeout, on_behalf=on_behalf, json=body)
        return _reply(data, conversation_id)

    async def converse_stream(
        self,
        text: str,
        conversation_id: str | None,
        device_id: str | None,
        language: str,
        agent_id: str,
        extra_system_prompt: str | None,
        timeout: float,
        user_id: str | None = None,
        character: str = "",
        channel: str = "voice",
        person: str = "",
        on_behalf: dict[str, Any] | None = None,
    ) -> AsyncIterator[str | ToolCallPart | Draft | Part | AgentReply]:
        """Forward one message and yield the answer while it is written: for
        voice each piece as a str and each tool call as it starts and ends
        (docs/spec/streaming.md), for Telegram each Draft and Part
        (docs/spec/telegram-streaming.md); then the whole answer as an
        AgentReply. An older service answers whole: then only the AgentReply
        comes."""
        body = {
            "text": text,
            "conversation_id": conversation_id or "",
            "device_id": device_id or "",
            "language": language,
            "agent_id": agent_id,
            "extra_system_prompt": extra_system_prompt or "",
            "user_id": user_id or "",
            "channel": channel,
            "stream": True,
        }
        if person:
            body["person"] = person
        # The character whose agent handles the turn (docs/spec/characters.md
        # in miraassist/mira-app); none for Mira, and an older service
        # ignores it.
        if character:
            body["character"] = character
        path = "/v1/conversation"
        # The timeout holds until the first piece and between two pieces, not
        # for the whole answer: a story takes longer than any timeout.
        wait = aiohttp.ClientTimeout(total=None, sock_connect=timeout, sock_read=timeout)
        try:
            headers = self._call_headers("POST", path, self._json_bytes(body), on_behalf)
            async with self._session.post(self._url + path, headers=headers, timeout=wait, json=body) as resp:
                if resp.status == 401:
                    raise MiraAuthError("token rejected")
                if resp.status >= 400:
                    raise MiraError(f"POST {path}: HTTP {resp.status}")
                if not (resp.content_type or "").startswith("application/x-ndjson"):
                    yield _reply(await resp.json(), conversation_id)
                    return
                async for raw in resp.content:
                    if not (line := raw.strip()):
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        if channel != "telegram":
                            raise
                        # A Telegram line that does not parse is skipped: the
                        # last line brings the whole answer anyway
                        # (docs/spec/telegram-streaming.md, error paths).
                        _LOGGER.warning("Mira service sent a line that does not parse; skipped: %.200r", line)
                        continue
                    if "delta" in data:
                        yield str(data["delta"])
                    elif "draft" in data:
                        yield Draft(str(data["draft"]))
                    elif "part" in data:
                        yield Part(str(data["part"]))
                    elif call := data.get("tool_call"):
                        yield ToolCallPart(
                            str(call.get("id", "")), str(call.get("name", "")), str(call.get("arguments", ""))
                        )
                    elif call := data.get("tool_result"):
                        yield ToolCallPart(
                            str(call.get("id", "")), str(call.get("name", "")), result=str(call.get("result", ""))
                        )
                    elif "error" in data:
                        raise MiraError(f"POST {path}: {data['error']}")
                    else:
                        yield _reply(data, conversation_id)
                        return
                raise MiraError(f"POST {path}: the answer broke off")
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise MiraError(f"POST {path}: {err!r}") from err

    async def status(
        self, music_assistant: str | None = None, fritz: str | None = None, recorder: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """What waits, quiet mode and the problems. music_assistant is Music
        Assistant's version, which the service puts into its usage report
        beside this integration's (X-Mira-Integration; mira-app
        docs/spec/usage-reports.md, decision 21); fritz is Mira FRITZ!Box's,
        for the bulletins (docs/spec/bulletins.md, step 9); recorder is how long
        Home Assistant's recorder keeps, as parameters (docs/spec/routines.md,
        step 9). An older service ignores them all."""
        params = {k: v for k, v in (("music_assistant", music_assistant), ("fritz", fritz)) if v}
        params = params | (recorder or {}) or None
        return await self._request("GET", "/v1/status", 10, on_behalf=FOR_INTEGRATION, params=params)

    async def diagnostics(self) -> dict[str, Any]:
        """The service's diagnostics file, without personal data; a service
        before it answers 404 (MiraNotFound)."""
        return await self._request("GET", "/v1/diagnostics", 30, on_behalf=FOR_INTEGRATION)

    async def set_quiet_mode(self, enabled: bool, on_behalf: dict[str, Any] | None = None) -> None:
        """Switch the service's quiet mode."""
        await self._request_for(on_behalf, "PUT", "/v1/quiet_mode", 10, json={"enabled": enabled})

    async def set_room_quiet_mode(self, area: str, enabled: bool, on_behalf: dict[str, Any] | None = None) -> None:
        """Switch a room's quiet mode (mira-app docs/spec/room-quiet.md);
        MiraNotFound when the area is no room of the service's."""
        await self._request_for(
            on_behalf, "PUT", f"/v1/rooms/{quote(area, safe='')}/quiet_mode", 10, json={"enabled": enabled}
        )

    async def send_message(self, message: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Queue a message; the service decides when and where it is delivered."""
        return await self._request_for(on_behalf, "POST", "/v1/messages", 10, json=message)

    async def ack_message(self, message_id: str, on_behalf: dict[str, Any] | None = None) -> None:
        """Acknowledge a message, as Mira's page does with the service's token
        (docs/spec/urgent-calls.md, decision 14); 404 (MiraNotFound) when the
        service knows no message with this id."""
        await self._request_for(on_behalf, "POST", f"/v1/ui/messages/{quote(message_id, safe='')}/ack", 10)

    async def run_job(self, skill: str, job: str, on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """mira.run_job: queue a scheduled job as "run now" does; answers at
        the start, not when the job is done (mira-app docs/spec/run-job.md)."""
        path = f"/v1/jobs/{quote(skill, safe='')}/{quote(job, safe='')}/run"
        return await self._request_for(on_behalf, "POST", path, 10)

    async def ask(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """mira.ask: an automation's question; answers with its id at once, the
        answer comes later as the event mira_answer (mira-app
        docs/spec/automation-question.md)."""
        return await self._request_for(on_behalf, "POST", "/v1/questions", 10, json=request)

    async def assess(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Let the service judge an observation and queue a message if it is worth one."""
        return await self._request_for(on_behalf, "POST", "/v1/assess", 60, json=request)

    async def check(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """mira.check: the watch group checked once. MiraNotFound from a
        service older than the group watch."""
        return await self._request_for(on_behalf, "POST", "/v1/check", 20, json=request)

    async def decide(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ask the service a yes/no question about the house; no message."""
        return await self._request_for(on_behalf, "POST", "/v1/decide", 60, json=request)

    async def evaluate(self, task: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """ai_task.evaluate on one of Mira's decision models
        (docs/spec/decision-models.md in miraassist/mira-app): the service
        asks the model and answers in Home Assistant's form. The bound covers
        the service's own request to the model with its pictures."""
        return await self._request_for(on_behalf, "POST", "/v1/evaluate", 120, json=task)

    async def generate(self, task: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """ai_task.generate_data on one of Mira's generation models
        (docs/spec/generation-tasks.md in miraassist/mira-app): the service
        has the model do the task and answers {data}. The bound covers the
        model's answer."""
        return await self._request_for(on_behalf, "POST", "/v1/generate", 120, json=task)

    async def agent(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call an agent: synchronously the request waits for the run, up to
        its timeout; asynchronously it returns the call id at once."""
        wait = 10 if request.get("mode") == "async" else float(request.get("timeout", 60)) + 15
        return await self._request_for(on_behalf, "POST", "/v1/agent", wait, json=request)

    async def start_skill(self, request: dict[str, Any], on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """mira.agent with skill: the skill's thread starts; its id comes
        back. MiraNotFound from a service older than that."""
        return await self._request_for(on_behalf, "POST", "/v1/agent/skill", 20, json=request)

    async def agent_result(self, call_id: str, on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """A run's record by its call id."""
        return await self._request_for(on_behalf, "POST", "/v1/agent/result", 10, json={"call_id": call_id})

    async def agent_cancel(self, call_id: str, on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Cancel a running run."""
        return await self._request_for(on_behalf, "POST", "/v1/agent/cancel", 10, json={"call_id": call_id})

    async def mail(self, mail: dict[str, Any]) -> dict[str, Any]:
        """Hand over one mail of a mail calendar; waits while the model reads it."""
        return await self._request("POST", "/v1/mail", 320, on_behalf=FOR_INTEGRATION, json=mail)

    async def compact_profile(self, on_behalf: dict[str, Any] | None = None) -> dict[str, Any]:
        """Rebuild the memory profile from the stored facts now."""
        return await self._request_for(on_behalf, "POST", "/v1/ui/memory/compact", 180)

    async def general(self) -> dict[str, Any]:
        """What the options' "General" sets at the service: the persona and
        whether the web search is on."""
        sections = await self._request("GET", "/v1/ui/config", 10, on_behalf=FOR_INTEGRATION) or {}
        search = (sections.get("web_search") or {}).get("value") or {}
        notifier = (sections.get("notifier") or {}).get("value")
        return {
            "persona": _persona(sections),
            "web_search": bool(search.get("enabled", True)),
            # The whole section, since it is replaced as a whole; the hold in
            # minutes, None when this service does not know it.
            "notifier": notifier if isinstance(notifier, dict) else None,
            "own_message_hold": _minutes(notifier.get("own_message_hold")) if isinstance(notifier, dict) else None,
        }

    async def characters(self) -> dict[str, Any] | None:
        """What the options' "Characters" edit (docs/spec/characters.md in
        miraassist/mira-app, decision 11): Mira's persona and model, the other
        characters, and the models to choose from. None from a service that
        has no characters yet."""
        sections = await self._request("GET", "/v1/ui/config", 10, on_behalf=FOR_INTEGRATION) or {}
        if "characters" not in sections or "voice_model" not in sections:
            return None
        edit = await self._request("GET", "/v1/ui/edit", 10, on_behalf=FOR_INTEGRATION) or {}
        chars = (sections.get("characters") or {}).get("value") or []
        return {
            "persona": _persona(sections),
            "voice_model": str((sections.get("voice_model") or {}).get("value") or ""),
            "characters": [c for c in chars if isinstance(c, dict) and c.get("id")],
            "models": sorted((edit.get("models") or {}).keys()),
        }

    async def set_sections(self, sections: dict[str, Any]) -> None:
        """Save settings sections at the service, which checks them first
        (MiraInvalidConfig)."""
        await self._request("PUT", "/v1/ui/config", 10, on_behalf=FOR_INTEGRATION, json=sections)

    async def set_general(self, changes: dict[str, Any]) -> None:
        """Change the persona and/or the web search switch; the service checks
        them first (MiraInvalidConfig)."""
        body: dict[str, Any] = {}
        if "persona" in changes:
            body["persona"] = changes["persona"]
        if "web_search" in changes:
            body["web_search"] = {"enabled": bool(changes["web_search"])}
        if "notifier" in changes:
            body["notifier"] = changes["notifier"]
        if body:
            await self._request("PUT", "/v1/ui/config", 10, on_behalf=FOR_INTEGRATION, json=body)

    async def oauth_login(self, skill: str) -> dict[str, Any]:
        """What a skill's login at a service starts with, client secret
        included (docs/spec/oauth.md). MiraNotFound for a skill without one, or
        a service from before connections; MiraInvalidConfig while client id or
        secret is missing."""
        return await self._request("GET", f"/v1/oauth/{quote(skill, safe='')}", 10, on_behalf=FOR_INTEGRATION)

    async def put_oauth_token(self, skill: str, token: dict[str, Any]) -> None:
        """Hand the tokens of a finished login to the service, once."""
        body = {
            k: token[k]
            for k in ("access_token", "refresh_token", "token_type", "scope", "expires_in", "expires_at")
            if k in token
        }
        await self._request("PUT", f"/v1/oauth/{quote(skill, safe='')}/token", 10, on_behalf=FOR_INTEGRATION, json=body)

    async def managed_config(self) -> dict[str, Any]:
        """Watchers, persons and rooms as the service has them now."""
        return await self._request("GET", "/v1/ui/ha", 10, on_behalf=FOR_INTEGRATION)

    async def set_managed_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Replace watchers, persons and rooms; from now on HA manages them."""
        return await self._request("PUT", "/v1/ui/ha", 20, on_behalf=FOR_INTEGRATION, json=config)

    async def release_managed_config(self) -> None:
        """Hand watchers, persons and rooms back to the service's own web UI."""
        await self._request("DELETE", "/v1/ui/ha", 10, on_behalf=FOR_INTEGRATION)


def _persona(sections: dict[str, Any]) -> str:
    """The persona as the forms show it: empty, its starting text, which is
    what holds then (docs/spec/characters.md in miraassist/mira-app, decision
    13); an older service sends none."""
    section = sections.get("persona") or {}
    return str(section.get("value") or section.get("default") or "")
