"""Config flow: the connection test decides between entry and error."""

import base64
import json
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from homeassistant import config_entries
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.mira.access import keep_rejoin, rejoin_token
from custom_components.mira.api import MiraAuthError, rejoin_key
from custom_components.mira.config_flow import MiraConfigFlow
from custom_components.mira.const import (
    CONF_AGENT_TOKEN,
    CONF_IMPORTED,
    CONF_PIPELINES,
    CONF_PRIVATE_KEY,
    CONF_TIMEOUT,
    CONF_TOKEN_GIVEN,
    DOMAIN,
)
from custom_components.mira.signing import HEADER_CALL, Signer

from .conftest import AGENT_ID, AGENT_URL
from .test_access import admin_token


async def _start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def test_agent_with_token_in_its_config(hass, aioclient_mock):
    """An agent whose token is in its mira.yaml (or one from before
    pairing): the address, then the token."""
    aioclient_mock.get(f"{AGENT_URL}/v1/pair", status=404)
    aioclient_mock.get(f"{AGENT_URL}/v1/health", status=401)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL + "/"})
    assert result["step_id"] == "token"
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/health", json={"status": "ok"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = dict(result["data"])
    # The entry's key for its signed calls (mira-app docs/spec/permissions.md).
    assert len(data.pop("private_key", "")) == 43
    assert data == {CONF_URL: AGENT_URL, CONF_TOKEN: "secret", CONF_PIPELINES: []}
    assert aioclient_mock.mock_calls[0][3]["Authorization"] == "Bearer secret"


async def test_wrong_token(hass, aioclient_mock):
    aioclient_mock.get(f"{AGENT_URL}/v1/pair", json={"id": AGENT_ID, "pairs": False})
    aioclient_mock.get(f"{AGENT_URL}/v1/health", status=401)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}


async def test_unreachable_agent(hass, aioclient_mock):
    aioclient_mock.get(f"{AGENT_URL}/v1/pair", exc=TimeoutError())
    aioclient_mock.get(f"{AGENT_URL}/v1/health", exc=TimeoutError())
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_same_agent_only_once(hass, aioclient_mock, entry):
    aioclient_mock.get(f"{AGENT_URL}/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": True})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# What the agent answers on GET /v1/setup/providers (internal/llm/providers.go).
PROVIDERS = [
    {"key": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1"},
    {"key": "gemini", "name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"},
]


def _new_agent(aioclient_mock, models=("qwen3", "gemma3"), model="", health="ok"):
    aioclient_mock.get(
        f"{AGENT_URL}/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": True, "setup_mode": True, "model": model}
    )
    aioclient_mock.get(f"{AGENT_URL}/v1/setup/providers", json={"providers": PROVIDERS})
    aioclient_mock.post(f"{AGENT_URL}/v1/setup/models", json={"models": list(models)})
    aioclient_mock.get(f"{AGENT_URL}/v1/health", json={"status": health, "id": AGENT_ID})
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False})
    aioclient_mock.put(f"{AGENT_URL}/v1/ui/ha", json={"managed": True})


def _calls(aioclient_mock, path):
    return [c[2] for c in aioclient_mock.mock_calls if c[0] == "POST" and str(c[1]).endswith(path)]


async def _to(hass, result, step):
    """A branch of the overview."""
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "summary", result
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": step})


async def _finish(hass, result, token=None):
    """The summary's "Start using Mira", then a token pasted: one of the
    owner's made in the profile unless given."""
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "summary", result
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "finish"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "finish", result
    if token is None:
        _, token = await admin_token(hass, await hass.auth.async_get_owner())
    with patch("custom_components.mira.config_flow.ensure_mcp_server", AsyncMock()) as mcp:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": token})
    return result, mcp


async def test_HD30_new_agent_is_paired_with_the_pasted_token_only_at_the_end(hass, aioclient_mock, hass_owner_user):
    """A new agent: the AI model from a server of one's own, tried at once;
    nothing is paired and no token made before "Start using Mira", which
    asks for a token, then pairs and sets up in one call with it
    (docs/spec/hacs-default.md, 4). The integration makes no token and no
    user."""
    _new_agent(aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/setup/probe", json={"status": "ok"})
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert result["step_id"] == "summary"
    # "Start using Mira" only once nothing is missing.
    assert "finish" not in result["menu_options"]
    result = await _to(hass, result, "model_source")
    assert result["step_id"] == "model_source"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"source": "custom"})
    assert result["step_id"] == "model_server"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": "http://192.168.1.30:11434/v1/"}
    )
    assert result["step_id"] == "model"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"model": "qwen3"})
    assert result["step_id"] == "summary"
    assert "http://192.168.1.30:11434/v1, qwen3" in result["description_placeholders"]["status"]
    llm = {"kind": "custom", "base_url": "http://192.168.1.30:11434/v1", "model": "qwen3", "api_key": ""}
    assert _calls(aioclient_mock, "/v1/setup/probe") == [{"llm": llm}]
    assert not _calls(aioclient_mock, "/v1/pair")
    users = await hass.auth.async_get_users()
    refresh, token = await admin_token(hass, hass_owner_user)
    before = set(hass_owner_user.refresh_tokens)

    result, mcp = await _finish(hass, result, token)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    mcp.assert_awaited_once()
    data = result["data"]
    assert data[CONF_TOKEN] == "agent-token" and data[CONF_IMPORTED]
    assert data[CONF_AGENT_TOKEN] == refresh.id and data[CONF_TOKEN_GIVEN]
    assert token not in str(data)
    assert await hass.auth.async_get_users() == users
    assert set(hass_owner_user.refresh_tokens) == before
    (pair,) = _calls(aioclient_mock, "/v1/pair")
    assert pair["code"] == "" and pair["llm"] == llm and pair["ha_token"] == token


async def test_pm37_the_setup_dialog_signs_its_calls_after_the_pairing(hass, aioclient_mock, hass_owner_user):
    """PM-37 (mira-app docs/spec/permissions.md, step 11): the pairing pins the
    dialog's key, so a service of stage 2 refuses its token alone; waiting for
    the start, the dialog signs with that key (issue #15)."""
    _new_agent(aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/setup/probe", json={"status": "ok"})
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result = await _to(hass, result, "model_source")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"source": "custom"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": "http://192.168.1.30:11434/v1/"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"model": "qwen3"})
    _, token = await admin_token(hass, hass_owner_user)
    result, _ = await _finish(hass, result, token)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    calls = aioclient_mock.mock_calls
    paired = next(i for i, c in enumerate(calls) if c[0] == "POST" and str(c[1]).endswith("/v1/pair"))
    public_key = calls[paired][2]["public_key"]
    waits = [c for c in calls[paired + 1 :] if str(c[1]).endswith("/v1/health")]
    assert waits
    for call in waits:
        jwt = call[3][HEADER_CALL]
        head, claims, sig = jwt.split(".")
        assert json.loads(_b64d(head))["jwk"]["x"] == public_key
        assert json.loads(_b64d(claims))["htu"] == "/v1/health"
        Ed25519PublicKey.from_public_bytes(_b64d(public_key)).verify(_b64d(sig), f"{head}.{claims}".encode())
    # The key the entry keeps is the one handed over.
    assert Signer(result["data"][CONF_PRIVATE_KEY], "").public_key == public_key


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


async def test_HD31_the_setup_refuses_a_token_that_cannot_be_miras(hass, aioclient_mock, hass_owner_user):
    """A wrong token stays in the form with its error; nothing is paired."""
    await keep_rejoin(hass, AGENT_ID, "secret")
    _paired_agent(aioclient_mock, rejoin=False)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": "not a token"})
    assert result["step_id"] == "finish" and result["errors"] == {"token": "invalid_token"}
    assert not _calls(aioclient_mock, "/v1/pair") and not _calls(aioclient_mock, "/v1/setup")


async def test_HD02_provider_asks_only_for_the_key_and_says_what_failed(hass, aioclient_mock, hass_owner_user):
    """A cloud provider has its address built in; a model without tools is
    said plainly in the form, right where it can be changed."""
    _new_agent(aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/setup/probe", status=422, json={"error": "gemma3", "reason": "no_tools"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result = await _to(hass, result, "model_source")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"source": "openai"})
    assert result["step_id"] == "model_key"
    # A wrong click, the dialog closed and opened again: back at the overview.
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["step_id"] == "summary"
    result = await _to(hass, result, "model_source")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"source": "gemini"})
    assert result["step_id"] == "model_key"
    assert result["description_placeholders"]["provider"] == "Google Gemini"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"api_key": " key "})
    assert result["step_id"] == "model"
    assert _calls(aioclient_mock, "/v1/setup/models") == [
        {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "api_key": "key"}
    ]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"model": "gemma3"})
    assert result["step_id"] == "model" and result["errors"] == {"base": "model_no_tools"}


async def test_HD01_another_integrations_key_is_never_read(hass, aioclient_mock, hass_owner_user):
    """A loaded AI integration with a key in Home Assistant is no choice:
    only the agent's providers and a server of one's own are
    (docs/spec/hacs-default.md, decision 1)."""
    ai = MockConfigEntry(
        domain="google_generative_ai_conversation",
        title="Google Generative AI",
        data={"api_key": "ha-key"},
        state=config_entries.ConfigEntryState.LOADED,
    )
    ai.add_to_hass(hass)
    _new_agent(aioclient_mock)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result = await _to(hass, result, "model_source")
    options = [o["value"] for o in result["data_schema"].schema["source"].config["options"]]
    assert options == ["openai", "gemini", "custom"]
    assert "ha-key" not in str(aioclient_mock.mock_calls)
    ai.mock_state(hass, config_entries.ConfigEntryState.NOT_LOADED)


async def test_agent_paired_before_takes_a_code_at_the_end(hass, aioclient_mock, hass_owner_user):
    """An agent paired before keeps its model; the code is used when
    pairing, and a wrong one sends back to the summary, which offers to
    enter it again."""
    aioclient_mock.get(f"{AGENT_URL}/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": False, "model": "qwen3"})
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", status=403)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert result["step_id"] == "summary" and "pair" in result["menu_options"]
    assert "qwen3" in result["description_placeholders"]["status"]
    assert "finish" not in result["menu_options"]
    result = await _to(hass, result, "pair")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "000000"})
    assert result["step_id"] == "summary"
    result, _ = await _finish(hass, result)
    assert result["step_id"] == "summary" and "pair" in result["menu_options"]
    assert result["description_placeholders"]["error"]


def _paired_agent(aioclient_mock, rejoin=True):
    """An agent paired before, that keeps its model; after an unpair it
    says the Home Assistant that let go may come back without a code."""
    aioclient_mock.get(
        f"{AGENT_URL}/v1/pair",
        json={"id": AGENT_ID, "pairs": True, "open": False, "rejoin": rejoin, "model": "qwen3"},
    )
    aioclient_mock.get(f"{AGENT_URL}/v1/health", json={"status": "ok", "id": AGENT_ID})
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={"pending_messages": 0, "quiet_mode": False})
    aioclient_mock.put(f"{AGENT_URL}/v1/ui/ha", json={"managed": True})


async def test_the_home_assistant_that_let_go_pairs_again_without_a_code(hass, aioclient_mock, hass_owner_user):
    """Removed and added again: this Home Assistant kept the old token and
    shows its key instead of a code. The token itself is not sent."""
    await keep_rejoin(hass, AGENT_ID, "old-token")
    _paired_agent(aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert result["step_id"] == "summary"
    assert "pair" not in result["menu_options"] and "finish" in result["menu_options"]
    # The agent lists models only to its token: its model stays.
    assert "model_source" not in result["menu_options"]
    result, _ = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    (pair,) = _calls(aioclient_mock, "/v1/pair")
    assert pair["code"] == "" and pair["rejoin"] == rejoin_key("old-token")
    assert "old-token" not in str(pair)
    assert await rejoin_token(hass, AGENT_ID) is None


async def test_another_home_assistant_needs_the_code_after_an_unpair(hass, aioclient_mock, hass_owner_user):
    """The agent let go of some Home Assistant, not of this one."""
    _paired_agent(aioclient_mock)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert "pair" in result["menu_options"] and "finish" not in result["menu_options"]


async def test_a_rejoin_the_agent_refuses_asks_for_a_code(hass, aioclient_mock, hass_owner_user):
    """The agent was paired anew elsewhere meanwhile: the kept token is
    worth nothing, and the summary asks for a code."""
    await keep_rejoin(hass, AGENT_ID, "old-token")
    _paired_agent(aioclient_mock)
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", status=403)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    result, _ = await _finish(hass, result)
    assert result["step_id"] == "summary" and "pair" in result["menu_options"]
    assert "finish" not in result["menu_options"]


async def test_a_token_kept_from_an_agent_that_never_let_go_is_used(hass, aioclient_mock, hass_owner_user):
    """Removed while the agent was away: it is still paired with the token
    this Home Assistant kept, which is used as it is, without a code."""
    await keep_rejoin(hass, AGENT_ID, "secret")
    _paired_agent(aioclient_mock, rejoin=False)
    aioclient_mock.post(f"{AGENT_URL}/v1/setup", json={"status": "restarting"})
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})
    assert "pair" not in result["menu_options"] and "finish" in result["menu_options"]
    result, _ = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"][CONF_TOKEN] == "secret"
    assert not _calls(aioclient_mock, "/v1/pair") and _calls(aioclient_mock, "/v1/setup")
    assert await rejoin_token(hass, AGENT_ID) is None


def test_the_rejoin_key_matches_the_agent():
    """The vector from internal/setup TestPairing: both sides compute alike."""
    assert rejoin_key("tok") == "76b92092ff58480858952b129a074924c5e3b7d9be99e6b7ad207fa29c3cd774"


async def test_options_set_timeout(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "general"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_TIMEOUT: 30})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_TIMEOUT] == 30


# Retries: docs/spec/retry.md, step 6.


async def test_RY50_setup_does_not_wait_on_a_refused_token(hass):
    flow = MiraConfigFlow()
    flow.hass = hass
    client = Mock()
    client.health = AsyncMock(side_effect=MiraAuthError("token rejected"))
    with (
        patch.object(flow, "_client", return_value=client),
        patch("custom_components.mira.config_flow.asyncio.sleep", AsyncMock()),
        pytest.raises(MiraAuthError),
    ):
        await flow._wait_ready()
    assert client.health.await_count == 1


async def test_RY51_setup_waits_for_a_service_that_restarts(hass, aioclient_mock):
    flow = MiraConfigFlow()
    flow.hass = hass
    flow._url, flow._token = AGENT_URL, "t"
    aioclient_mock.get(f"{AGENT_URL}/v1/health", exc=aiohttp.ClientConnectionError())
    calls = 0

    async def tick(_):
        nonlocal calls
        calls += 1
        if calls == 3:
            aioclient_mock.clear_requests()
            aioclient_mock.get(f"{AGENT_URL}/v1/health", json={"status": "ok"})

    with patch("custom_components.mira.config_flow.asyncio.sleep", side_effect=tick):
        await flow._wait_ready()
    assert calls == 3


# A setup that does not finish: docs/spec/setup-recovery.md, step 2.


async def _added(hass):
    result = await _start(hass)
    return await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: AGENT_URL})


async def _paired_without_entry(hass, aioclient_mock, token=None):
    """A new agent that answers the pairing and then stays in setup mode
    (a service whose limited start says setup): the wait gives up."""
    _new_agent(aioclient_mock, model="qwen3", health="setup")
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _added(hass)
    with patch("custom_components.mira.config_flow.SETUP_WAIT", 0):
        result, _ = await _finish(hass, result, token)
    return result


async def test_su05_the_setup_finishes_on_a_limited_start(hass, aioclient_mock, hass_owner_user):
    """The limited start says limited after the pairing: the wait ends with
    its first answer, the entry is made, the kept token is forgotten."""
    _new_agent(aioclient_mock, model="qwen3", health="limited")
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _added(hass)
    with patch("custom_components.mira.config_flow.asyncio.sleep", AsyncMock()) as sleep:
        result, _ = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"][CONF_TOKEN] == "agent-token"
    assert sleep.await_count == 1
    assert await rejoin_token(hass, AGENT_ID) is None


async def test_su06_the_token_is_kept_as_soon_as_the_pairing_answers(hass, aioclient_mock, hass_owner_user):
    """The wait gives up after the pairing: no entry, the token kept, and
    the summary says what is true."""
    result = await _paired_without_entry(hass, aioclient_mock)
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "summary", result
    assert not hass.config_entries.async_entries(DOMAIN)
    assert await rejoin_token(hass, AGENT_ID) == "agent-token"
    error = result["description_placeholders"]["error"]
    assert "Mira is paired but does not start" in error and "no pairing code is needed" in error
    assert "Pairing did not work" not in error


async def test_su07_a_new_dialog_after_a_failed_setup_needs_no_code(hass, aioclient_mock, hass_owner_user):
    """The dialog is closed after the failed wait; the service says it is
    paired. Added again: no code, the setup with the kept token, the entry."""
    _, token = await admin_token(hass, hass_owner_user)
    result = await _paired_without_entry(hass, aioclient_mock, token)
    hass.config_entries.flow.async_abort(result["flow_id"])
    aioclient_mock.clear_requests()
    _paired_agent(aioclient_mock, rejoin=False)
    aioclient_mock.post(f"{AGENT_URL}/v1/setup", json={"status": "restarting"})
    result = await _added(hass)
    assert result["step_id"] == "summary"
    assert "pair" not in result["menu_options"] and "finish" in result["menu_options"]
    result, _ = await _finish(hass, result, token)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"][CONF_TOKEN] == "agent-token"
    assert not _calls(aioclient_mock, "/v1/pair") and _calls(aioclient_mock, "/v1/setup")
    assert await rejoin_token(hass, AGENT_ID) is None


async def test_su08_keeping_the_token_fails(hass, aioclient_mock, hass_owner_user, caplog):
    """Home Assistant's storage refuses the write: a warning with the
    service's id, never the token, and the setup goes on."""
    _new_agent(aioclient_mock, model="qwen3")
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "agent-token"})
    result = await _added(hass)
    with (
        patch(
            "custom_components.mira.config_flow.keep_rejoin",
            AsyncMock(side_effect=HomeAssistantError("disk full")),
        ),
        patch("custom_components.mira.config_flow.asyncio.sleep", AsyncMock()),
    ):
        result, _ = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    (warning,) = [r for r in caplog.records if "Could not keep the token" in r.getMessage()]
    assert AGENT_ID in warning.getMessage() and "disk full" in warning.getMessage()
    assert "agent-token" not in caplog.text


async def test_su09_a_pairing_that_fails_keeps_nothing(hass, aioclient_mock, hass_owner_user):
    """The service refuses the pairing: nothing kept, and the summary says
    the pairing did not work."""
    _new_agent(aioclient_mock, model="qwen3")
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", status=500, json={"error": "store broken"})
    result = await _added(hass)
    result, _ = await _finish(hass, result)
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "summary", result
    assert "Pairing did not work" in result["description_placeholders"]["error"]
    assert await rejoin_token(hass, AGENT_ID) is None


# The dialog on a limited start: docs/spec/setup-recovery.md, step 4.


def _nothing_done(aioclient_mock):
    return not _calls(aioclient_mock, "/v1/pair") and not _calls(aioclient_mock, "/v1/setup")


@pytest.mark.parametrize("paired", [False, True], ids=["never paired", "paired before"])
async def test_su11_the_dialog_ends_on_a_limited_start_after_the_address(hass, aioclient_mock, paired):
    """mira.yaml cannot be read: the dialog ends with what to do; nothing
    is paired, set up or kept, also for a service this Home Assistant
    holds a kept token of."""
    if paired:
        await keep_rejoin(hass, AGENT_ID, "old-token")
    aioclient_mock.get(
        f"{AGENT_URL}/v1/pair",
        json={"id": AGENT_ID, "pairs": True, "open": not paired, "rejoin": paired, "model": "", "limited": True},
    )
    result = await _added(hass)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "limited", result
    assert _nothing_done(aioclient_mock)
    assert await rejoin_token(hass, AGENT_ID) == ("old-token" if paired else None)
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_su12_the_dialog_ends_on_a_discovered_limited_start(hass, aioclient_mock):
    """A limited start announced on the network: the same end, before
    anything else."""
    from ipaddress import ip_address

    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

    host = "192.168.1.20"
    aioclient_mock.get(
        f"http://{host}:8787/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": True, "limited": True}
    )
    info = ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        hostname="mira.local.",
        name="Mira._mira._tcp.local.",
        port=8787,
        type="_mira._tcp.local.",
        properties={"id": AGENT_ID, "version": "dev"},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=info
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "limited", result
    assert _nothing_done(aioclient_mock)


def _from_supervisor(config):
    from homeassistant.helpers.service_info.hassio import HassioServiceInfo

    return HassioServiceInfo(config=config, name="Mira", slug="1a2b3c4d_mira", uuid="0123456789abcdef")


APP_URL = "http://1a2b3c4d-mira:8787"
APP_CONFIG = {"host": "1a2b3c4d-mira", "port": 8787, "id": AGENT_ID, "addon": "Mira"}


async def test_AP05_a_mira_found_by_the_supervisor_is_offered(hass, aioclient_mock):
    """The app's announcement leads to the dialog of a found Mira, at the
    app's host name."""
    aioclient_mock.get(f"{APP_URL}/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": True, "model": ""})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=_from_supervisor(APP_CONFIG)
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "confirm", result
    assert result["description_placeholders"] == {"url": APP_URL}
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == AGENT_ID
    assert flow["context"]["title_placeholders"] == {"name": "Mira", "url": APP_URL, "host": "1a2b3c4d-mira:8787"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "summary", result


async def test_AP06_a_known_mira_keeps_her_address_while_it_answers(hass, aioclient_mock):
    """Set up with localhost: the Supervisor's address does not replace it."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=AGENT_ID, data={CONF_URL: "http://localhost:8787", CONF_TOKEN: "t"}
    )
    entry.add_to_hass(hass)
    aioclient_mock.get("http://localhost:8787/v1/pair", json={"id": AGENT_ID, "pairs": True, "open": False})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=_from_supervisor(APP_CONFIG)
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured", result
    assert entry.data[CONF_URL] == "http://localhost:8787"


@pytest.mark.parametrize("missing", ["id", "host", "port"])
async def test_AP07_an_announcement_without_id_host_or_port_ends_the_dialog(hass, aioclient_mock, caplog, missing):
    config = {k: v for k, v in APP_CONFIG.items() if k != missing}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=_from_supervisor(config)
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_id", result
    assert "without its id, host or port" in caplog.text and str(config) in caplog.text
    assert not aioclient_mock.mock_calls
