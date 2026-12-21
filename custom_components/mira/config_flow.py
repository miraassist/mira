"""Config flow for Mira (docs/spec/setup.md).

The service announces itself by mDNS (_mira._tcp), so Home Assistant offers it
under "Discovered". A new service pairs without a code, gets Home Assistant's
access and an AI model, and becomes the assistants' conversation agent. Mira's settings for a person
or a satellite are set under "Configure" and stored on that person or
satellite; see managed.py.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .access import (
    HA_TOKEN_SCHEMA,
    assistants,
    check_token,
    ensure_mcp_server,
    forget_rejoin,
    ha_url,
    keep_rejoin,
    rejoin_token,
)
from .api import MiraAuthError, MiraBadCode, MiraClient, MiraError, MiraInvalidConfig, proof, rejoin_key
from .const import (
    CONF_AGENT_TOKEN,
    CONF_IMPORTED,
    CONF_OWN_HOLD,
    CONF_PERSONA,
    CONF_PIPELINES,
    CONF_PRIVATE_KEY,
    CONF_SIDEBAR,
    CONF_TIMEOUT,
    CONF_TOKEN_GIVEN,
    CONF_WEB_SEARCH,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from .managed import (
    ACCEPT,
    all_persons,
    all_satellites,
    entity_name,
    notify_targets,
    own_choices,
    person_settings,
    satellite_form_settings,
    save_settings,
)
from .models import CUSTOM, KIND_CLOUD, KIND_CUSTOM, ModelSource, Providers
from .oauth import ConnectSteps
from .signing import Signer, new_private_key

USER_SCHEMA = vol.Schema({vol.Required(CONF_URL, default="http://localhost:8787"): str})
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): str})
CODE_SCHEMA = vol.Schema({vol.Required("code"): str})

# How long the service may take to start anew after setup.
SETUP_WAIT = 60

_LOGGER = logging.getLogger(__name__)

# The guide's setup section, linked from the first form.
GUIDE = "https://github.com/miraassist/mira-app/blob/main/docs/guide/{}.md#{}"

# What the service says went wrong with a model, as the form's error.
MODEL_ERRORS = {"unreachable", "bad_key", "no_model", "no_tools", "server_error"}

# The few words the model choice needs that name no product.
WORDS = {
    "de": {
        "custom": "Eigener Server (Adresse eingeben)",
        "keeps": "bleibt {model}",
        "none": "keinem (später unter Einstellungen → Sprachassistenten)",
        "code": "Kopplungscode",
        "model": "KI-Modell",
        "answers": "Mira verwenden in",
        "missing": "fehlt noch",
        "bad_code": "Der Kopplungscode stimmt nicht oder ist schon verbraucht. Er steht im Protokoll von Mira; gib ihn neu ein.",
        "failed": "Das Koppeln hat nicht geklappt: {error}",
        "not_started": "Mira ist gekoppelt, startet aber nicht: {error}. Warum, steht in Miras Protokoll (bei der Mira-App unter Einstellungen → Apps → Mira → Protokoll, bei Docker docker logs mira). Füge Mira danach hier erneut hinzu; ein Kopplungscode ist dafür nicht nötig.",
    },
    "en": {
        "custom": "Own server (enter its address)",
        "keeps": "stays {model}",
        "none": "none (later under Settings → Voice assistants)",
        "code": "Pairing code",
        "model": "AI model",
        "answers": "Use Mira in",
        "missing": "still missing",
        "bad_code": "The pairing code is wrong or used up. It is in Mira's log; enter it again.",
        "failed": "Pairing did not work: {error}",
        "not_started": "Mira is paired but does not start: {error}. Mira's log says why (for the Mira app under Settings → Apps → Mira → Log, for Docker docker logs mira). Then add Mira here again; no pairing code is needed.",
    },
    "it": {
        "custom": "Server proprio (inserisci il suo indirizzo)",
        "keeps": "resta {model}",
        "none": "nessuno (più tardi sotto Impostazioni → Assistenti vocali)",
        "code": "Codice di abbinamento",
        "model": "Modello di IA",
        "answers": "Usa Mira in",
        "missing": "manca ancora",
        "bad_code": "Il codice di abbinamento è sbagliato o già usato. Si trova nel registro di Mira; inseriscilo di nuovo.",
        "failed": "L'abbinamento non è riuscito: {error}",
        "not_started": "Mira è abbinata ma non parte: {error}. Il registro di Mira dice perché (per l'app Mira sotto Impostazioni → Applicazioni → Mira → Registro, per Docker docker logs mira). Poi aggiungi di nuovo Mira qui; non serve un codice di abbinamento.",
    },
}


def _words(hass: HomeAssistant) -> dict[str, str]:
    return WORDS.get((hass.config.language or "en")[:2], WORDS["en"])


def _model_error(err: MiraError, errors: dict[str, str], placeholders: dict[str, str]) -> None:
    """The service's reason as the form's error, its detail below."""
    reason = getattr(err, "reason", "")
    errors["base"] = f"model_{reason}" if reason in MODEL_ERRORS else "setup_failed"
    placeholders["error"] = f"\n\n`{err}`"


def _best_host(info: ZeroconfServiceInfo) -> str:
    """The service's address to use: a plain IPv4 one of those it announced,
    else whatever Home Assistant found first."""
    for ip in info.ip_addresses:
        if ip.version == 4 and not ip.is_link_local and not ip.is_loopback:
            return str(ip)
    return info.host


class ModelSteps:
    """Choosing the AI model (LLM): where it comes from (a cloud provider or
    a server of one's own), then a model from what it offers. The service tries it with a real request
    before it keeps it. Used by the setup and by the options; _use_model
    does the rest."""

    _source: ModelSource | None = None
    _models: list[str] | None = None
    _providers: Providers | None = None

    def _model_client(self) -> MiraClient:
        raise NotImplementedError

    async def _use_model(self, llm: dict[str, Any]) -> ConfigFlowResult:
        raise NotImplementedError

    async def _reopened(self, step_id: str) -> ConfigFlowResult | None:
        """A dialog closed in this step and opened again; the setup goes
        back to its overview, the options stay."""
        return None

    async def async_step_model_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Where the model comes from: a provider, or a server of one's own."""
        if user_input is None and (back := await self._reopened("model_source")):
            return back
        if self._providers is None:
            try:
                self._providers = await self._model_client().providers()
            except MiraError as err:
                errors: dict[str, str] = {}
                placeholders = {"error": ""}
                _model_error(err, errors, placeholders)
                return self._source_form(errors, placeholders)
        words = _words(self.hass)
        if user_input is not None:
            choice = user_input["source"]
            if choice in self._providers:
                name, base_url = self._providers[choice]
                self._source = ModelSource(name, base_url, "", KIND_CLOUD)
                return await self.async_step_model_key()
            self._source = ModelSource(words["custom"], "", "", KIND_CUSTOM)
            return await self.async_step_model_server()
        return self._source_form(None, {"error": ""})

    def _source_form(self, errors: dict[str, str] | None, placeholders: dict[str, str]) -> ConfigFlowResult:
        providers = self._providers or {}
        words = _words(self.hass)
        options = [selector.SelectOptionDict(value=k, label=name) for k, (name, _) in providers.items()]
        options.append(selector.SelectOptionDict(value=CUSTOM, label=words["custom"]))
        return self.async_show_form(
            step_id="model_source",
            data_schema=vol.Schema(
                {
                    vol.Required("source", default=options[0]["value"]): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST)
                    )
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_model_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The key for a cloud provider."""
        if user_input is None and (back := await self._reopened("model_key")):
            return back
        assert self._source
        if user_input is not None:
            self._source.api_key = user_input["api_key"].strip()
            return await self._list_models("model_key")
        return self._key_form({}, {"error": ""})

    def _key_form(self, errors: dict[str, str], placeholders: dict[str, str]) -> ConfigFlowResult:
        assert self._source
        return self.async_show_form(
            step_id="model_key",
            data_schema=vol.Schema(
                {
                    vol.Required("api_key"): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
            description_placeholders={"provider": self._source.label, **placeholders},
        )

    async def async_step_model_server(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A server of one's own: its address as the service sees it, maybe a key."""
        if user_input is None and (back := await self._reopened("model_server")):
            return back
        assert self._source
        if user_input is not None:
            self._source.base_url = user_input["base_url"].strip().rstrip("/")
            self._source.label = self._source.base_url
            self._source.api_key = user_input.get("api_key", "").strip()
            return await self._list_models("model_server")
        return self._server_form({}, {"error": ""})

    def _server_form(self, errors: dict[str, str], placeholders: dict[str, str]) -> ConfigFlowResult:
        assert self._source
        return self.async_show_form(
            step_id="model_server",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required("base_url"): str,
                        vol.Optional("api_key"): selector.TextSelector(
                            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                        ),
                    }
                ),
                {"base_url": self._source.base_url},
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _list_models(self, back: str) -> ConfigFlowResult:
        """Ask the server for its models; on failure, back to the form."""
        assert self._source
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        try:
            self._models = await self._model_client().models(self._source.base_url, self._source.api_key)
        except MiraError as err:
            _model_error(err, errors, placeholders)
        if not errors:
            return await self.async_step_model()
        if back == "model_key":
            return self._key_form(errors, placeholders)
        return self._server_form(errors, placeholders)

    async def async_step_model(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The model from the list; the service tries it before keeping it."""
        if user_input is None and (back := await self._reopened("model")):
            return back
        assert self._source
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            self._source.model = user_input["model"]
            llm = {
                "kind": self._source.kind,
                "base_url": self._source.base_url,
                "model": self._source.model,
                "api_key": self._source.api_key,
            }
            try:
                return await self._use_model(llm)
            except MiraError as err:
                _model_error(err, errors, placeholders)
            except (RuntimeError, TimeoutError) as err:
                errors["base"], placeholders["error"] = "setup_failed", f"\n\n`{err}`"
        models = sorted(self._models or [])
        default = self._source.model if self._source.model else vol.UNDEFINED
        return self.async_show_form(
            step_id="model",
            data_schema=vol.Schema(
                {
                    vol.Required("model", default=default): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=models, custom_value=True)
                    )
                }
            ),
            errors=errors,
            description_placeholders={"server": self._source.label, **placeholders},
        )


class MiraConfigFlow(ConnectSteps, ModelSteps, AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Find the service, then an overview that says what is chosen and what
    is missing, with its branches: the AI model, the assistants Mira
    answers in, "Pair". Every branch comes back to it, also when its
    dialog was closed and opened again. Nothing is done at the service or in
    Home Assistant before "Pair", so a setup broken off leaves nothing
    behind (docs/spec/setup.md)."""

    VERSION = 1
    # For Home Assistant's OAuth steps of a skill's connection (oauth.py).
    DOMAIN = DOMAIN

    _url: str = ""
    # The service's token: entered (mira.yaml) or handed out when pairing.
    _token: str = ""
    # A pairing code, for a service that was paired before.
    _code: str | None = None
    # Instead of a code: the service let go of this Home Assistant before.
    _rejoin: str = ""
    # The model the service has already, if any.
    _agent_model: str = ""
    _llm: dict[str, Any] | None = None
    _pipelines: list[str] | None = None
    _error: str = ""
    _data: dict[str, Any] | None = None
    # The step last shown: a step run again without input while it is
    # shown means its dialog was opened again.
    _shown: str = ""

    @callback
    def async_show_form(self, *, step_id: str | None = None, **kwargs: Any) -> ConfigFlowResult:
        self._shown = step_id or ""
        return super().async_show_form(step_id=step_id, **kwargs)

    @callback
    def async_show_menu(self, *, step_id: str | None = None, **kwargs: Any) -> ConfigFlowResult:
        self._shown = step_id or ""
        return super().async_show_menu(step_id=step_id, **kwargs)

    async def _reopened(self, step_id: str) -> ConfigFlowResult | None:
        if self._shown == step_id:
            return await self.async_step_summary()
        return None

    async def _answers(self, url: str) -> bool:
        """Whether a service answers at this address."""
        try:
            await MiraClient(async_get_clientsession(self.hass), url, "").pairing()
        except MiraError:
            return False
        return True

    async def _proves(self, url: str, token: str) -> bool:
        """Whether the service at this address holds the token, shown without
        sending it. A service before 0.11.0 cannot show it and stays where it
        was; updating it lets it move."""
        nonce = secrets.token_hex(16)
        try:
            answer = await MiraClient(async_get_clientsession(self.hass), url, "").prove(nonce)
        except MiraError:
            return False
        return bool(token) and hmac.compare_digest(answer, proof(token, nonce))

    async def _token_works(self, token: str) -> bool:
        try:
            await self._client(token).health()
        except MiraError:
            return False
        return True

    def _key(self) -> str:
        """The key this entry signs its calls with, made once per flow
        (mira-app docs/spec/permissions.md, decision 7)."""
        if not getattr(self, "_private_key", ""):
            self._private_key = new_private_key()
        return self._private_key

    def _client(self, token: str = "") -> MiraClient:
        """The dialog's client; it signs once the pairing handed over the
        dialog's key, which the service pins from then on (mira-app
        docs/spec/permissions.md, step 11). Before, it does not: another
        entry's key may still be pinned."""
        signer = Signer(self._key(), self.flow_id) if getattr(self, "_key_handed", False) else None
        return MiraClient(async_get_clientsession(self.hass), self._url, token or self._token, signer)

    def _model_client(self) -> MiraClient:
        return self._client()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The service's address, when it was not found on the network."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._url = user_input[CONF_URL].rstrip("/")
            self._async_abort_entries_match({CONF_URL: self._url})
            try:
                status = await self._client().pairing()
            except MiraError:
                status = None
                try:
                    await self._client().health()
                except MiraAuthError:
                    pass  # a service from before pairing: it wants its token
                except MiraError:
                    errors["base"] = "cannot_connect"
            if not errors:
                if status and status.get("id"):
                    await self.async_set_unique_id(status["id"])
                    self._abort_if_unique_id_configured(updates={CONF_URL: self._url})
                return await self._step_auth(status, discovered=False)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
            description_placeholders={"guide": self._guide()},
        )

    def _guide(self) -> str:
        if self.hass.config.language.startswith("de"):
            return GUIDE.format("de", "einrichtung")
        return GUIDE.format("en", "setup")

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """A service announced itself on the network."""
        agent_id = discovery_info.properties.get("id")
        if not agent_id:
            return self.async_abort(reason="no_id")
        host = _best_host(discovery_info)
        ipv6 = ":" in host
        if ipv6:
            host = f"[{host}]"
        url = f"http://{host}:{discovery_info.port}"
        return await self._found(agent_id, url, discovery_info.name.split(".")[0], f"{host}:{discovery_info.port}")

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """The Mira app announced itself through the Supervisor, with its host
        name on the Supervisor's network (docs/spec/app.md in mira-app, Found
        by Home Assistant)."""
        config = discovery_info.config
        agent_id, host, port = config.get("id"), config.get("host"), config.get("port")
        if not agent_id or not host or not port:
            _LOGGER.warning("The Mira app announced itself without its id, host or port: %s", config)
            return self.async_abort(reason="no_id")
        host = f"{host}:{port}"
        return await self._found(str(agent_id), f"http://{host}", discovery_info.name, host)

    async def _found(self, agent_id: str, url: str, name: str, host: str) -> ConfigFlowResult:
        """A service found on the network or through the Supervisor."""
        ipv6 = url.startswith("http://[")
        await self.async_set_unique_id(agent_id)
        # A known agent keeps the address it has as long as that answers: an
        # agent announces several, and one of them may be gone tomorrow. An
        # IPv6 address is never taken over for it (usually a temporary one).
        known = next((e for e in self._async_current_entries(include_ignore=False) if e.unique_id == agent_id), None)
        if known is not None and (ipv6 or await self._answers(known.data[CONF_URL])):
            return self.async_abort(reason="already_configured")
        # The id is announced openly: the service at the new address must show
        # it holds the entry's token before the token is sent there.
        if known is not None and not await self._proves(url, known.data.get(CONF_TOKEN, "")):
            return self.async_abort(reason="not_proven")
        self._abort_if_unique_id_configured(updates={CONF_URL: url})
        # An entry from before agents had ids: same address, same agent.
        for entry in self._async_current_entries(include_ignore=False):
            if entry.unique_id is None and entry.data.get(CONF_URL) == url:
                self.hass.config_entries.async_update_entry(entry, unique_id=agent_id)
                return self.async_abort(reason="already_configured")
        self._url = url
        self.context["title_placeholders"] = {"name": name, "url": url, "host": host}
        try:
            status = await self._client().pairing()
        except MiraError:
            status = None
        return await self._step_auth(status, discovered=True)

    async def _step_auth(self, status: dict[str, Any] | None, discovered: bool) -> ConfigFlowResult:
        """A service that pairs: the first time a click (for a discovered
        one), later a code; a service whose token is in its mira.yaml, or
        from before pairing, wants that token."""
        if status and status.get("limited"):
            # mira.yaml cannot be read: nothing is paired until it is
            # corrected (docs/spec/setup-recovery.md, decision 6).
            _LOGGER.info("Mira at %s cannot read her mira.yaml; the setup ends until it is corrected", self._url)
            return self.async_abort(reason="limited")
        if not status or not status.get("pairs"):
            return await self.async_step_token()
        self._agent_model = str(status.get("model") or "")
        agent_id = str(status.get("id") or "")
        old = None if status.get("open") else await rejoin_token(self.hass, agent_id)
        if old and status.get("rejoin"):
            # This Home Assistant let go of the service: it shows the key of
            # the old token and needs no code.
            self._rejoin = rejoin_key(old)
            if discovered:
                return await self.async_step_confirm()
        elif old and await self._token_works(old):
            # The service was away when this Home Assistant removed it, so it
            # never let go: the token it had still holds.
            self._token = old
            if discovered:
                return await self.async_step_confirm()
        elif not status.get("open"):
            self._code = ""
        elif discovered:
            return await self.async_step_confirm()
        return await self.async_step_summary()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A new service was found; nothing happens yet."""
        if user_input is not None:
            return await self.async_step_summary()
        self._set_confirm_only()
        return self.async_show_form(step_id="confirm", description_placeholders={"url": self._url})

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The service was paired with another Home Assistant: the code from
        its log, written when that one let go. It is used,
        and checked, only when pairing at the end."""
        if user_input is None and (back := await self._reopened("pair")):
            return back
        if user_input is not None:
            self._code = user_input["code"].strip()
            self._error = ""
            return await self.async_step_summary()
        return self.async_show_form(
            step_id="pair", data_schema=CODE_SCHEMA, description_placeholders={"url": self._url}
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The token, for a service whose token is set in its mira.yaml."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._token = user_input[CONF_TOKEN]
            try:
                health = await self._client().health()
            except MiraAuthError:
                errors["base"] = "invalid_auth"
            except MiraError:
                errors["base"] = "cannot_connect"
            if not errors:
                if health.get("id") and not self.unique_id:
                    await self.async_set_unique_id(health["id"])
                    self._abort_if_unique_id_configured(updates={CONF_URL: self._url})
                if health.get("status") != "setup":
                    # Set up by its mira.yaml: only the assistants.
                    return await self.async_step_assistants()
                self._agent_model = str(health.get("model") or "")
                return await self.async_step_summary()
        return self.async_show_form(
            step_id="token", data_schema=TOKEN_SCHEMA, errors=errors, description_placeholders={"url": self._url}
        )

    async def _use_model(self, llm: dict[str, Any]) -> ConfigFlowResult:
        await self._model_client().probe(llm)
        self._llm = llm
        self._error = ""
        return await self.async_step_summary()

    async def async_step_assistants(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Which assistants get Mira as their conversation agent; the
        preferred one is ticked. Done once Mira's entity exists."""
        if user_input is None and (back := await self._reopened("assistants")):
            return back
        pipelines = assistants(self.hass)
        if user_input is not None or not pipelines:
            self._pipelines = (user_input or {}).get(CONF_PIPELINES, [])
            if not self._pairs_or_sets_up():
                return self._create()
            return await self.async_step_summary()
        default = self._pipelines if self._pipelines is not None else [p for p, (_, pref) in pipelines.items() if pref]
        return self.async_show_form(
            step_id="assistants",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_PIPELINES, default=default): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=p, label=name) for p, (name, _) in pipelines.items()
                            ],
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    def _pairs_or_sets_up(self) -> bool:
        """Whether "Pair" still has to happen: always, unless the service is
        set up by its mira.yaml and was added with its token."""
        return not self._token or bool(self._agent_model) or self._llm is not None or self._code is not None

    async def async_step_summary(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The overview: what is chosen, what is missing, and the branches;
        "Pair" does it all."""
        words = _words(self.hass)
        names = assistants(self.hass)
        if self._pipelines is None:
            self._pipelines = [p for p, (_, pref) in names.items() if pref]
        lines = [f"- **Mira:** {self._url}"]
        missing = []
        if self._code is not None:
            lines.append(f"- **{words['code']}:** " + ("✓" if self._code else words["missing"]))
            if not self._code:
                missing.append(words["code"])
        if self._llm:
            source = self._source.label if self._source else self._llm["base_url"]
            lines.append(f"- **{words['model']}:** ✓ {source}, {self._llm['model']}")
        elif self._agent_model:
            lines.append(f"- **{words['model']}:** ✓ " + words["keeps"].format(model=self._agent_model))
        else:
            lines.append(f"- **{words['model']}:** {words['missing']}")
            missing.append(words["model"])
        chosen = ", ".join(names[p][0] for p in self._pipelines if p in names) or words["none"]
        lines.append(f"- **{words['answers']}:** {chosen}")
        # "Start using Mira" shows only once nothing is missing.
        # A paired agent keeps its model (changed later under Configure):
        # it lists models only to the token.
        options = ["pair"] if self._code is not None else [] if self._rejoin else ["model_source"]
        if names:
            options.append("assistants")
        if not missing:
            options.append("finish")
        return self.async_show_menu(
            step_id="summary",
            menu_options=options,
            description_placeholders={
                "status": "\n".join(lines),
                "error": f"\n\n**{self._error}**" if self._error else "",
            },
        )

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """ "Start using Mira": the admin pastes an admin's long-lived token
        for her (docs/spec/hacs-default.md, 4); checked, then HA's MCP server,
        and the service paired and set up in one call; it starts anew and is
        waited for. The integration makes no token."""
        if user_input is None:
            return self.async_show_form(step_id="finish", data_schema=HA_TOKEN_SCHEMA)
        refresh, error = check_token(self.hass, user_input["token"])
        if error:
            return self.async_show_form(step_id="finish", data_schema=HA_TOKEN_SCHEMA, errors={"token": error})
        ha_token = user_input["token"].strip()
        words = _words(self.hass)
        self._error = ""
        handed = False
        try:
            await ensure_mcp_server(self.hass)
            if self._token:
                await self._client().setup(ha_url(self.hass), ha_token, self._llm)
            else:
                self._token = await self._client().pair(
                    self._code or "",
                    ha_url(self.hass),
                    ha_token,
                    self._llm,
                    self._rejoin,
                    public_key=Signer(self._key(), "").public_key,
                )
                self._key_handed = True
                await self._keep_token()
            handed = True
            await self._wait_ready()
        except MiraBadCode:
            self._error = words["bad_code"]
            if self._rejoin:
                # The service does not know this Home Assistant any more:
                # the code from its log, then.
                self._rejoin, self._code = "", ""
        except (MiraError, RuntimeError, TimeoutError) as err:
            # Handed over, the service has this Home Assistant; only its
            # start failed (docs/spec/setup-recovery.md, decision 2).
            self._error = words["not_started" if handed else "failed"].format(error=err)
        if self._error:
            return await self.async_step_summary()
        if self.unique_id:
            await forget_rejoin(self.hass, self.unique_id)
        self._data = {CONF_IMPORTED: True, CONF_AGENT_TOKEN: refresh.id, CONF_TOKEN_GIVEN: True}
        return self._create()

    async def _keep_token(self) -> None:
        """The pairing answered: the service is paired with this Home
        Assistant from now on. Its token is kept at once, so that a new
        dialog needs no code when this one ends without an entry
        (docs/spec/setup-recovery.md, decision 2)."""
        if not self.unique_id:
            return
        try:
            await keep_rejoin(self.hass, self.unique_id, self._token)
        except (HomeAssistantError, OSError) as err:
            _LOGGER.warning(
                "Could not keep the token of Mira %s; should this setup end without an entry, adding Mira "
                "again needs a reset of Mira: %s",
                self.unique_id,
                err,
            )

    def _create(self) -> ConfigFlowResult:
        data = {CONF_URL: self._url, CONF_TOKEN: self._token, CONF_PRIVATE_KEY: self._key(), **(self._data or {})}
        return self.async_create_entry(title="Mira", data={**data, CONF_PIPELINES: self._pipelines or []})

    async def _wait_ready(self) -> None:
        """The service starts anew with what it got; wait until it runs.

        Only a service not reached yet is asked again; a refused token or
        another answer ends the wait at once (docs/spec/retry.md, row 11).
        """
        for attempt in range(SETUP_WAIT):
            await asyncio.sleep(1)
            try:
                health = await self._client().health()
            except MiraError as err:
                if not err.retryable:
                    raise
                _LOGGER.debug("Mira not reached yet (attempt %d of %d): %s", attempt + 1, SETUP_WAIT, err)
                continue
            if health.get("status") != "setup":
                return
        raise TimeoutError("the service did not start within a minute")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MiraOptionsFlow()


# Field names inside the per-person and per-satellite sections. Home
# Assistant translates a section's fields by the section's key, and those
# keys are names of persons and satellites, so the fields carry readable
# names themselves, in Home Assistant's language.
FIELD_NAMES = {
    "de": {
        "channels": "Kanäle (notify-Ziele, z. B. Telegram-Chat, Companion-App)",
        "accept_from": "Nachrichten annehmen von",
        "alone_is_me": "Allein zu Hause sind die Satelliten ich",
        "calendars": "Eigene Kalender (leer: der Kalender, der so heißt wie die Person)",
        "todo_lists": "Eigene To-do-Listen (leer: die Liste, die so heißt wie die Person)",
        "presence": "Bewegungsmelder",
        "morning": "Beim Hereinkommen ansagen",
        "indicator": "Anzeige (z. B. LED-Ring)",
        "primary": "Hauptsatellit im Raum (bei mehreren: spricht, wo nicht klar ist, welcher)",
        "name": "Name",
        "persona": "Persönlichkeit",
        "model": "Modell",
        "device_control": "Haus steuern (aus: nur zum Unterhalten, ohne Geräte und Werkzeuge von Home Assistant)",
    },
    "en": {
        "channels": "Channels (notify targets, e.g. Telegram chat, companion app)",
        "accept_from": "Take messages from",
        "alone_is_me": "Alone at home, the satellites are me",
        "calendars": "Own calendars (empty: the calendar named like the person)",
        "todo_lists": "Own to-do lists (empty: the list named like the person)",
        "presence": "Motion sensors",
        "morning": "Announce on entry",
        "indicator": "Indicator (e.g. LED ring)",
        "primary": "Main satellite in the room (with several: speaks where it is not clear which one)",
        "name": "Name",
        "persona": "Personality",
        "model": "Model",
        "device_control": "Control the house (off: only for talking, without Home Assistant's devices and tools)",
    },
    "it": {
        "channels": "Canali (destinazioni notify, ad es. chat Telegram, app complementare)",
        "accept_from": "Accetta messaggi da",
        "alone_is_me": "Quando sono solo in casa, i satelliti sono io",
        "calendars": "Calendari propri (vuoto: il calendario che porta il nome della persona)",
        "todo_lists": "Liste di cose da fare proprie (vuoto: la lista che porta il nome della persona)",
        "presence": "Sensori di movimento",
        "morning": "Annuncia all'ingresso",
        "indicator": "Indicatore (ad es. anello LED)",
        "primary": "Satellite principale nella stanza (con più satelliti: parla quando non è chiaro quale)",
        "name": "Nome",
        "persona": "Personalità",
        "model": "Modello",
        "device_control": "Comanda la casa (disattivato: solo per conversare, senza i dispositivi e gli strumenti di Home Assistant)",
    },
}


class MiraOptionsFlow(ModelSteps, OptionsFlow):
    """General options, and Mira's settings on Home Assistant's persons and
    satellites: one form each, with a collapsible section per person or
    satellite, filled with what is set now. The settings are stored on the
    persons and satellites themselves (managed.py)."""

    # The persona and the web search switch as the service had them when the
    # form opened; None without the service.
    _general: dict[str, Any] | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init", menu_options=["general", "model", "characters", "persons", "satellites"]
        )

    def _model_client(self) -> MiraClient:
        return self.config_entry.runtime_data.client

    async def async_step_model(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Another AI model: where it comes from first, then the model."""
        if self._source is None:
            return await self.async_step_model_source()
        return await ModelSteps.async_step_model(self, user_input)

    async def _use_model(self, llm: dict[str, Any]) -> ConfigFlowResult:
        await self._model_client().setup(None, None, llm)
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_general(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # The persona and the web search switch live at the service, like
        # everything it is asked for per request; the entry keeps only what
        # the integration itself needs. Without the service those fields are
        # left out, so nothing is overwritten blindly.
        runtime = getattr(self.config_entry, "runtime_data", None)
        client = runtime.client if runtime else None
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            data = dict(user_input)
            changes: dict[str, Any] = {}
            # The persona is edited under "Characters" only (docs/spec/
            # characters.md in miraassist/mira-app, decision 11).
            data.pop(CONF_PERSONA, None)
            search = data.pop(CONF_WEB_SEARCH, None)
            if self._general is not None and search is not None and search != self._general["web_search"]:
                changes["web_search"] = search
            hold = data.pop(CONF_OWN_HOLD, None)
            if (
                self._general is not None
                and self._general["notifier"] is not None
                and hold is not None
                and hold != self._general["own_message_hold"]
            ):
                changes["notifier"] = {**self._general["notifier"], "own_message_hold": f"{int(hold)}m"}
            if client and changes:
                try:
                    await client.set_general(changes)
                except MiraInvalidConfig as err:
                    errors["base"], placeholders["error"] = "invalid_config", str(err)
                except MiraError:
                    errors["base"] = "cannot_connect"
            if not errors:
                return self.async_create_entry(data=dict(self.config_entry.options) | data)
        else:
            try:
                self._general = await client.general() if client else None
            except MiraError:
                self._general = None
        options = self.config_entry.options
        fields: dict[Any, Any] = {
            vol.Required(CONF_TIMEOUT, default=options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)): vol.All(
                int, vol.Range(min=3, max=120)
            ),
            vol.Required(CONF_SIDEBAR, default=options.get(CONF_SIDEBAR, True)): bool,
        }
        if self._general is not None and self._general["own_message_hold"] is not None:
            fields[vol.Required(CONF_OWN_HOLD, default=self._general["own_message_hold"])] = vol.All(
                int, vol.Range(min=0, max=240)
            )
        if self._general is not None:
            fields[vol.Required(CONF_WEB_SEARCH, default=self._general["web_search"])] = bool
        return self.async_show_form(
            step_id="general", data_schema=vol.Schema(fields), errors=errors, description_placeholders=placeholders
        )

    # What the service had when "Characters" opened.
    _characters: dict[str, Any] | None = None

    async def async_step_characters(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Every character, Mira first (docs/spec/characters.md in
        miraassist/mira-app, decision 11): a section each with its persona and
        model, the others with their name too. Characters are made and
        removed on Mira's page; here they are only edited."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        client = entry.runtime_data.client
        if user_input is None or self._characters is None:
            try:
                self._characters = await client.characters()
            except MiraError:
                return self.async_abort(reason="cannot_connect")
            if self._characters is None:
                return self.async_abort(reason="no_characters")
            user_input = None
        current = self._characters
        names = self._names()
        main = "main"
        models = selector.SelectSelector(
            selector.SelectSelectorConfig(options=[main] + [m for m in current["models"] if m != main])
        )
        mira = vol.Schema(
            {
                vol.Optional(names["persona"]): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
                vol.Required(names["model"], default=main): models,
            }
        )
        other = vol.Schema(
            {
                vol.Required(names["name"]): str,
                **mira.schema,
                vol.Required(names["device_control"], default=True): selector.BooleanSelector(),
            }
        )
        # A section's key is its title: the character's name as it is now.
        keys = {"Mira": ""}
        for c in current["characters"]:
            keys[str(c.get("name") or c["id"])] = str(c["id"])
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            values = {keys[k]: v for k, v in user_input.items() if k in keys}

            def model(v: dict[str, Any]) -> str:
                # main is the default: no model named.
                chosen = str(v.get(names["model"]) or main)
                return "" if chosen == main else chosen

            sections: dict[str, Any] = {
                "persona": str(values.get("", {}).get(names["persona"]) or "").strip(),
                "voice_model": model(values.get("", {})),
                "characters": [
                    {
                        "id": c["id"],
                        "name": str(values.get(c["id"], {}).get(names["name"]) or c.get("name") or "").strip(),
                        "persona": str(values.get(c["id"], {}).get(names["persona"]) or "").strip(),
                        "model": model(values.get(c["id"], {})),
                        # decision 16: absent is on, so only off is sent
                        **(
                            {}
                            if values.get(c["id"], {}).get(names["device_control"], c.get("device_control", True))
                            else {"device_control": False}
                        ),
                    }
                    for c in current["characters"]
                ],
            }
            try:
                await client.set_sections(sections)
            except MiraInvalidConfig as err:
                errors["base"], placeholders["error"] = "invalid_config", str(err)
            except MiraError:
                errors["base"] = "cannot_connect"
            if not errors:
                self._characters = None
                await entry.runtime_data.coordinator.async_request_refresh()
                return self.async_create_entry(data=dict(entry.options))

        def filled(cid: str) -> dict[str, Any]:
            if user_input and (sent := next((v for k, v in user_input.items() if keys.get(k) == cid), None)):
                return sent
            if not cid:
                return {names["persona"]: current["persona"], names["model"]: current["voice_model"] or main}
            c = next(x for x in current["characters"] if x["id"] == cid)
            return {
                names["name"]: c.get("name") or "",
                names["persona"]: c.get("persona") or "",
                names["model"]: c.get("model") or main,
                names["device_control"]: c.get("device_control", True) is not False,
            }

        schema = vol.Schema(
            {
                vol.Required(key): section(
                    self.add_suggested_values_to_schema(other if cid else mira, filled(cid)), {"collapsed": True}
                )
                for key, cid in keys.items()
            }
        )
        return self.async_show_form(
            step_id="characters", data_schema=schema, errors=errors, description_placeholders=placeholders
        )

    async def async_step_persons(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        fields = self._named(
            {
                vol.Optional("channels"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=notify_targets(self.hass),
                        custom_value=True,
                        multiple=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional("accept_from", default="all"): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=list(ACCEPT), translation_key="accept_from")
                ),
                vol.Optional("alone_is_me", default=False): selector.BooleanSelector(),
                # A person's own calendars and lists: only exposed ones
                # (docs/spec/personal-calendars.md, decision 6).
                vol.Optional("calendars"): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        include_entities=[c["id"] for c in own_choices(self.hass, "calendar")], multiple=True
                    )
                ),
                vol.Optional("todo_lists"): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        include_entities=[c["id"] for c in own_choices(self.hass, "todo")], multiple=True
                    )
                ),
            }
        )
        return await self._sections("persons", all_persons(self.hass), person_settings(self.hass), fields, user_input)

    async def async_step_satellites(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        fields = self._named(
            {
                vol.Optional("presence"): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="binary_sensor", multiple=True)
                ),
                vol.Optional("morning", default=False): selector.BooleanSelector(),
                vol.Optional("indicator"): selector.EntitySelector(selector.EntitySelectorConfig(domain="light")),
                vol.Optional("primary", default=False): selector.BooleanSelector(),
            }
        )
        return await self._sections(
            "satellites", all_satellites(self.hass), satellite_form_settings(self.hass), fields, user_input
        )

    def _names(self) -> dict[str, str]:
        return FIELD_NAMES.get((self.hass.config.language or "en")[:2], FIELD_NAMES["en"])

    def _named(self, fields: dict[Any, Any]) -> vol.Schema:
        """The fields under their readable names."""
        names = self._names()
        return vol.Schema({type(k)(names[str(k)], **_marker_args(k)): v for k, v in fields.items()})

    async def _sections(
        self,
        step_id: str,
        entities: list[str],
        current: dict[str, dict[str, Any]],
        fields: vol.Schema,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        if not entities:
            return self.async_abort(reason=f"no_{step_id}")
        # A section is named by what it is for; its key is the name, which
        # the form shows as the section's title.
        keys: dict[str, str] = {}
        for entity in entities:
            name = entity_name(self.hass, entity)
            keys[name if name not in keys else f"{name} ({entity})"] = entity
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            back = {v: k for k, v in self._names().items()}
            changes = {keys[k]: {back.get(f, f): x for f, x in v.items()} for k, v in user_input.items() if k in keys}
            if step_id == "persons":
                # A cleared selector leaves its key out; this form shows the
                # own calendars and lists, so a missing one is cleared, not
                # kept (save_settings keeps what a form leaves out).
                for data in changes.values():
                    data.setdefault("calendars", [])
                    data.setdefault("todo_lists", [])
            try:
                if step_id == "persons":
                    await save_settings(self.hass, entry, persons=changes)
                else:
                    await save_settings(self.hass, entry, satellites=changes)
            except (ValueError, MiraInvalidConfig) as err:
                errors["base"], placeholders["error"] = "invalid_config", str(err)
            except MiraError:
                errors["base"] = "cannot_connect"
            if not errors:
                return self.async_create_entry(data=dict(entry.options))
        schema = vol.Schema(
            {
                vol.Required(key): section(
                    self.add_suggested_values_to_schema(
                        fields,
                        (user_input or {}).get(key)
                        or {self._names().get(f, f): x for f, x in current.get(entity, {}).items()},
                    ),
                    {"collapsed": not current.get(entity)},
                )
                for key, entity in keys.items()
            }
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )


def _marker_args(marker: vol.Marker) -> dict[str, Any]:
    """A marker's default and description, to rename it."""
    out: dict[str, Any] = {}
    if marker.default is not vol.UNDEFINED:
        out["default"] = marker.default
    if marker.description is not None:
        out["description"] = marker.description
    return out
