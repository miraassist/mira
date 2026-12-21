"""The Mira integration: forwards Assist conversations to the Mira service."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.components.homeassistant.exposed_entities import async_listen_entity_updates
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_TOKEN, CONF_URL, Platform
from homeassistant.core import CoreState, Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType

from .access import hand_back, keep_rejoin, use_mira_in
from .agents import async_register_agent_services
from .api import MiraClient, MiraError, MiraNotFound
from .automations import async_register_commands
from .backup import async_offer_restore
from .const import (
    CONF_IMPORTED,
    CONF_PIPELINE_AGENT,
    CONF_PIPELINES,
    CONF_PIPELINES_BEFORE,
    CONF_SIDEBAR,
    DOMAIN,
    EVENT_STARTED,
    PLACE_RECEIVER_SERVICE,
    QUESTION_SERVICE,
    RUN_JOB_SERVICE,
    VERSION,
)
from .coordinator import MiraCoordinator
from .labels import ensure_labels, remove_labels
from .mail import async_setup_mail
from .managed import (
    async_config,
    clear_area_repairs,
    ensure_primaries,
    import_settings,
    sync_area_repairs,
    sync_own_repairs,
)
from .panel import async_register_panel, async_register_views, async_remove_panel
from .signing import entry_signer, for_context
from .telegram import async_setup_telegram

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.AI_TASK,
    Platform.BUTTON,
    Platform.CONVERSATION,
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# A part of the house as a message's receiver: one room (area), one floor,
# or the areas with one label, at most one of them; the service checks them
# (mira-app docs/spec/room-receiver.md, decision 10).
PLACE_FIELDS = {
    vol.Optional("area"): cv.string,
    vol.Optional("floor"): cv.string,
    vol.Optional("label"): cv.string,
}

PLACE_FIELDS_NAMES = ("area", "floor", "label")

SERVICE_SEND_MESSAGE = "send_message"
SEND_MESSAGE_SCHEMA = vol.Schema(
    {
        vol.Required("text"): cv.string,
        vol.Optional("details"): cv.string,
        vol.Optional("importance", default=1): vol.All(vol.Coerce(int), vol.Range(min=0, max=3)),
        vol.Optional("receiver"): cv.string,
        **PLACE_FIELDS,
        vol.Optional("confidentiality"): vol.In(["normal", "confidential"]),
        vol.Optional("dedupe_key"): cv.string,
        vol.Optional("expires_in"): cv.string,
        vol.Optional("task"): cv.string,
    }
)

SERVICE_ACK_MESSAGE = "ack_message"
ACK_MESSAGE_SCHEMA = vol.Schema({vol.Required("message_id"): cv.string})

# mira.run_job (mira-app docs/spec/run-job.md): a scheduled job started by an
# automation.
SERVICE_RUN_JOB = "run_job"
RUN_JOB_SCHEMA = vol.Schema({vol.Required("skill"): cv.string, vol.Required("job"): cv.string})

# mira.ask (mira-app docs/spec/automation-question.md): an automation's
# question; the answer comes as the event mira_answer with the question's id.
SERVICE_ASK = "ask"
ASK_SCHEMA = vol.Schema(
    {
        vol.Required("question"): cv.string,
        # Kept as given: an unquoted yes/no in YAML is a boolean, refused in
        # ask() with a hint to quote it (it would otherwise become "True").
        vol.Optional("answers"): vol.All(cv.ensure_list, [vol.Any(bool, cv.string)]),
        vol.Required("expires_in"): cv.positive_time_period,
        vol.Optional("receiver"): cv.string,
        **PLACE_FIELDS,
    }
)

SERVICE_ASSESS = "assess"
SERVICE_DECIDE = "decide"
# What Mira looks up and condenses before judging (tasks/views.go).
DATA_SCHEMA = vol.All(
    cv.ensure_list,
    [
        vol.Schema(
            {
                vol.Required("entity_id"): cv.entity_id,
                vol.Optional("view", default="state"): vol.In(["state", "same_hour", "day", "upcoming"]),
            }
        )
    ],
)
JUDGEMENT_FIELDS = {
    vol.Optional("observation"): cv.string,
    vol.Optional("data"): DATA_SCHEMA,
    vol.Optional("memory"): vol.In(["relevant", "profile", "none"]),
    vol.Optional("task"): cv.string,
    vol.Optional("owner"): cv.string,
}
ASSESS_SCHEMA = vol.Schema(
    {
        vol.Required("goal"): cv.string,
        **JUDGEMENT_FIELDS,
        vol.Optional("cooldown"): cv.string,
        vol.Optional("notify"): cv.boolean,
        vol.Optional("receiver"): cv.string,
        **PLACE_FIELDS,
        vol.Optional("confidentiality"): vol.In(["normal", "confidential"]),
        vol.Optional("dedupe_key"): cv.string,
        vol.Optional("expires_in"): cv.string,
    }
)
DECIDE_SCHEMA = vol.Schema({vol.Required("question"): cv.string, **JUDGEMENT_FIELDS})

# mira.check (docs/spec/group-watch.md, C2): a watch group checked once.
SERVICE_CHECK = "check"
CHECK_SCHEMA = vol.Schema(
    {
        vol.Optional("scope"): vol.In(["openings", "lights", "motion"]),
        vol.Optional("areas"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("floors"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("receiver"): cv.string,
        vol.Optional("notify"): cv.boolean,
    }
)


@dataclass
class MiraData:
    """What a loaded entry holds."""

    client: MiraClient
    coordinator: MiraCoordinator


type MiraConfigEntry = ConfigEntry[MiraData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register Mira's actions for automations (mira.send_message,
    mira.assess, mira.decide, mira.agent and its result and cancel) and the
    commands the service manages its automations with."""

    def loaded() -> MiraConfigEntry:
        entries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED]
        if not entries:
            raise ServiceValidationError("Mira is not set up")
        return entries[0]

    def place_needs_service(entry: MiraConfigEntry, data: dict) -> None:
        """A message to a part of the house needs a service that knows it;
        an older one would announce it in the whole house (mira-app
        docs/spec/room-receiver.md, Errors)."""
        coordinator = entry.runtime_data.coordinator
        if any(data.get(f) for f in PLACE_FIELDS_NAMES) and coordinator.service_below(PLACE_RECEIVER_SERVICE):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="place_needs_update",
                translation_placeholders={"minimum": PLACE_RECEIVER_SERVICE, "service": coordinator.service_version},
            )

    async def send_message(call: ServiceCall) -> ServiceResponse:
        entry = loaded()
        place_needs_service(entry, call.data)
        try:
            result = await entry.runtime_data.client.send_message(dict(call.data), on_behalf=for_context(call.context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira did not accept the message: {err}") from err
        await entry.runtime_data.coordinator.async_request_refresh()
        return result

    async def assess(call: ServiceCall) -> ServiceResponse:
        """Mira judges what happened against the goal and, if it is worth
        it, says it: importance, wording and delivery are the service's."""
        entry = loaded()
        place_needs_service(entry, call.data)
        try:
            result = await entry.runtime_data.client.assess(dict(call.data), on_behalf=for_context(call.context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira could not assess: {err}") from err
        await entry.runtime_data.coordinator.async_request_refresh()
        return result

    async def decide(call: ServiceCall) -> ServiceResponse:
        """A yes/no answer from Mira, for the automation to act on
        (response_variable plus a template condition). No message."""
        try:
            return await loaded().runtime_data.client.decide(dict(call.data), on_behalf=for_context(call.context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira could not decide: {err}") from err

    hass.services.async_register(
        DOMAIN,
        SERVICE_SEND_MESSAGE,
        send_message,
        schema=SEND_MESSAGE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def ack_message(call: ServiceCall) -> None:
        """An automation marks a message done, e.g. an urgent one after its own
        call or SMS (docs/spec/urgent-calls.md, decision 14). Not tried again:
        the automation's trace shows the error."""
        entry = loaded()
        message_id = call.data["message_id"]
        try:
            await entry.runtime_data.client.ack_message(message_id, on_behalf=for_context(call.context))
        except MiraNotFound as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ack_unknown_message",
                translation_placeholders={"message_id": message_id},
            ) from err
        except MiraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ack_failed", translation_placeholders={"error": str(err)}
            ) from err
        await entry.runtime_data.coordinator.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_ACK_MESSAGE, ack_message, schema=ACK_MESSAGE_SCHEMA)

    async def ask(call: ServiceCall) -> ServiceResponse:
        """An automation's question delivered as a message that waits; the
        action returns at once with question_id, the answer comes as the
        event mira_answer (mira-app docs/spec/automation-question.md). Not
        tried again: the automation's trace shows the error; an older service
        is refused before calling."""
        entry = loaded()
        coordinator = entry.runtime_data.coordinator
        if coordinator.service_below(QUESTION_SERVICE):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ask_needs_update",
                translation_placeholders={"minimum": QUESTION_SERVICE, "service": coordinator.service_version},
            )
        for answer in call.data.get("answers", []):
            if isinstance(answer, bool):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="ask_answer_not_text",
                    translation_placeholders={"value": str(answer).lower()},
                )
        request = {k: v for k, v in call.data.items() if k != "expires_in"}
        request["expires_in"] = int(call.data["expires_in"].total_seconds())
        try:
            result = await entry.runtime_data.client.ask(request, on_behalf=for_context(call.context))
        except MiraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ask_failed", translation_placeholders={"error": str(err)}
            ) from err
        await coordinator.async_request_refresh()
        return {"question_id": result.get("question_id", "")}

    hass.services.async_register(
        DOMAIN, SERVICE_ASK, ask, schema=ASK_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )

    async def run_job(call: ServiceCall) -> None:
        """A scheduled job started now, also one that is off; the action
        waits only for the start, the result is the job's message
        (mira-app docs/spec/run-job.md). Not tried again: the automation's
        trace shows the error; an older service is refused before calling."""
        entry = loaded()
        skill, job = call.data["skill"], call.data["job"]
        coordinator = entry.runtime_data.coordinator
        if coordinator.service_below(RUN_JOB_SERVICE):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="run_job_needs_update",
                translation_placeholders={"minimum": RUN_JOB_SERVICE, "service": coordinator.service_version},
            )
        try:
            await entry.runtime_data.client.run_job(skill, job, on_behalf=for_context(call.context))
        except MiraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="run_job_failed",
                translation_placeholders={"skill": skill, "job": job, "error": str(err)},
            ) from err

    hass.services.async_register(DOMAIN, SERVICE_RUN_JOB, run_job, schema=RUN_JOB_SCHEMA)

    async def check(call: ServiceCall) -> ServiceResponse:
        """A watch group checked once by the service; an older service has
        no route for it (404) and the action says so. Not tried again: the
        automation's trace shows the error (docs/spec/group-watch.md)."""
        entry = loaded()
        try:
            result = await entry.runtime_data.client.check(dict(call.data), on_behalf=for_context(call.context))
        except MiraNotFound as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="check_needs_update") from err
        except MiraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="check_failed", translation_placeholders={"error": str(err)}
            ) from err
        await entry.runtime_data.coordinator.async_request_refresh()
        return result

    hass.services.async_register(
        DOMAIN, SERVICE_ASSESS, assess, schema=ASSESS_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CHECK, check, schema=CHECK_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DECIDE, decide, schema=DECIDE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    async_register_agent_services(hass, loaded)
    async_register_commands(hass)
    async_register_views(hass)
    ensure_labels(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MiraConfigEntry) -> bool:
    """Set up Mira from a config entry."""
    client = MiraClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN], entry_signer(hass, entry)
    )
    health = await _adopt(hass, entry, client)
    # The device shows the running integration code's version (VERSION; new
    # code needs a restart of Home Assistant, a reload is not enough) and
    # the service's from /v1/health.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Mira",
        manufacturer="Mira",
        entry_type=dr.DeviceEntryType.SERVICE,
        sw_version=f"Integration {VERSION} · Mira {health.get('version', '?')}",
    )
    coordinator = MiraCoordinator(
        hass,
        entry,
        client,
        agent_version=health.get("version"),
        agent_min_integration=health.get("min_integration"),
    )
    # Not first_refresh: a service that is down at boot must not take the
    # conversation entity with it. That entity speaks an error instead of
    # leaving the satellite silent; the sensor and switch go unavailable.
    await coordinator.async_refresh()
    entry.runtime_data = MiraData(client=client, coordinator=coordinator)
    # A snapshot left by a restore of Home Assistant: offer Mira's data back.
    await async_offer_restore(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await _use_in_assistants(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    # Once Home Assistant has started, compare at once what Assist sees with
    # what the service has, without waiting for the next poll.
    # A coroutine function: HA runs a plain lambda in the executor and never
    # awaits the coroutine it returns.
    async def _refresh(_hass: HomeAssistant) -> None:
        await coordinator.async_request_refresh()

    entry.async_on_unload(async_at_started(hass, _refresh))

    # The service restarted: it has none of the settings from Home Assistant
    # until they are sent again; send them now, not at the next poll
    # (docs/spec/editing.md, decision 10). Another service's start is not ours.
    @callback
    def _agent_started(event: Event) -> None:
        if event.data.get("id") != entry.unique_id:
            return
        _LOGGER.debug("The service started (version %s); sending its settings", event.data.get("version"))
        # Not the debounced request: one shortly before would hold it back.
        hass.async_create_task(coordinator.async_refresh())

    entry.async_on_unload(hass.bus.async_listen(EVENT_STARTED, _agent_started))
    # A satellite without an area is a repair (docs/spec/satellites-rooms.md);
    # once started, when every satellite is registered.
    entry.async_on_unload(async_at_started(hass, sync_area_repairs))
    # So is a person's chosen calendar or list that is gone or not exposed
    # (docs/spec/personal-calendars.md, decision 8).
    entry.async_on_unload(async_at_started(hass, sync_own_repairs))
    entry.async_on_unload(async_at_started(hass, ensure_primaries))
    entry.async_on_unload(lambda: clear_area_repairs(hass))
    # Telegram through Home Assistant's own integration (telegram.py).
    entry.async_on_unload(async_setup_telegram(hass, entry))
    # Mails of IMAP entries named like a mail application (mail.py).
    entry.async_on_unload(async_setup_mail(hass, entry))

    # A change of what Assist sees reaches the service at once, as does a new
    # entity, a satellite switched off or moved to another area, or a ring
    # added: the
    # rooms come from the registries. Changes in a burst (exposing many
    # entities in one go) are sent once, with what is current then.
    @callback
    def _resend() -> None:  # a callback: it runs in the event loop, not in a thread
        sync_area_repairs(hass)
        sync_own_repairs(hass)
        ensure_primaries(hass)
        _send_exposed(hass, entry)

    resend = Debouncer(hass, _LOGGER, cooldown=RESEND_COOLDOWN, immediate=False, function=_resend)
    entry.async_on_unload(resend.async_shutdown)
    entry.async_on_unload(async_listen_entity_updates(hass, "conversation", resend.async_schedule_call))

    @callback
    def _rooms_changed(event: Any) -> None:
        entity = event.data.get("entity_id") or ""
        if (
            event.event_type == dr.EVENT_DEVICE_REGISTRY_UPDATED
            # A new entity Home Assistant exposes on its own fires no
            # exposure event: sent at once, not with the next status check
            # (docs/spec/context.md, 1.3).
            or event.data.get("action") == "create"
            or entity.split(".")[0] in ("assist_satellite", "light")
            # A person's own calendar or list removed or renamed: its repair
            # (docs/spec/personal-calendars.md, step 8).
            or (entity.split(".")[0] in ("calendar", "todo") and event.data.get("action") in ("remove", "update"))
        ):
            resend.async_schedule_call()

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _rooms_changed))
    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _rooms_changed))
    if entry.options.get(CONF_SIDEBAR, True):
        async_register_panel(hass, "Mira")
        entry.async_on_unload(lambda: async_remove_panel(hass))
    return True


# RESEND_COOLDOWN gathers a burst of registry changes into one send.
RESEND_COOLDOWN = 1.0


@callback
def _send_exposed(hass: HomeAssistant, entry: MiraConfigEntry) -> None:
    """Sends the settings again, with what Assist now sees. Only while the
    integration manages them (after the first import)."""
    if not entry.data.get(CONF_IMPORTED) or hass.state is not CoreState.running:
        # While Home Assistant starts, its entities register one after the
        # other; a list sent now would be short. The status poll compares
        # the service's fingerprint with ours once it runs (coordinator.py).
        return

    async def send() -> None:
        try:
            await entry.runtime_data.client.set_managed_config(await async_config(hass, entry))
        except (MiraError, ValueError) as err:
            _LOGGER.warning("Could not tell the service what Assist sees: %s", err)

    hass.async_create_task(send())


async def _adopt(hass: HomeAssistant, entry: MiraConfigEntry, client: MiraClient) -> dict[str, Any]:
    """Give an entry from before agents had ids its id, and import the
    service's person and room settings onto HA's persons and satellites once. Both wait for
    the next start if the service is down now."""
    try:
        health = await client.health()
    except MiraError as err:
        # docs/spec/fallbacks.md, row 36.
        _LOGGER.info("Mira is not reachable yet (%s); her id and settings are taken over at the next start", err)
        health = {}
    agent_id = health.get("id")
    if (
        entry.unique_id is None
        and agent_id
        and not hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, agent_id)
    ):
        hass.config_entries.async_update_entry(entry, unique_id=agent_id)
    # Persons and rooms were subentries once; their settings live on HA's
    # persons and satellites now.
    for sid in list(entry.subentries):
        hass.config_entries.async_remove_subentry(entry, sid)
    if entry.data.get(CONF_IMPORTED):
        return health
    try:
        agent = await client.managed_config()
    except MiraError as err:
        _LOGGER.info("Importing persons and rooms waits for the service: %s", err)
        return health
    import_settings(hass, agent)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_IMPORTED: True})
    return health


async def _use_in_assistants(hass: HomeAssistant, entry: MiraConfigEntry) -> None:
    """Once, after setup: Mira becomes the conversation agent of the
    assistants chosen in the form; her entity exists only now."""
    chosen = entry.data.get(CONF_PIPELINES)
    if chosen is None:
        return
    entity_id = er.async_get(hass).async_get_entity_id("conversation", DOMAIN, entry.entry_id)
    if entity_id is None:
        return
    before = await use_mira_in(hass, chosen, entity_id)
    data = {k: v for k, v in entry.data.items() if k != CONF_PIPELINES}
    hass.config_entries.async_update_entry(
        entry, data={**data, CONF_PIPELINE_AGENT: entity_id, CONF_PIPELINES_BEFORE: before}
    )


async def _clean_up(client: MiraClient) -> None:
    """The service deletes its automations, skill scripts and blueprints
    before it lets go (docs/spec/removal.md); what it could not, and a
    service that could not, is warned about, and removing goes on."""
    try:
        done = await client.cleanup()
    except MiraError as err:
        _LOGGER.warning("Mira's automations, scripts and blueprints stay in Home Assistant: %s", err)
        return
    _LOGGER.info(
        "Mira cleaned up: %s automations, %s scripts, %s blueprints deleted",
        done.get("automations", 0),
        done.get("scripts", 0),
        done.get("blueprints", 0),
    )
    for path in done.get("kept") or []:
        _LOGGER.warning("Mira's blueprint %s stays: an automation that is not Mira's uses it", path)
    for failed in done.get("failed") or []:
        _LOGGER.warning("Mira could not clean up %s", failed)


async def async_remove_entry(hass: HomeAssistant, entry: MiraConfigEntry) -> None:
    """Hand persons and rooms back to the service's web UI, and the assistants
    back to Home Assistant's own agent; the service deletes its automations,
    scripts and blueprints, and Mira's labels go (docs/spec/removal.md). The
    token an admin gave Mira stays: it is the admin's, removed in their
    profile (docs/spec/hacs-default.md, 4). A service that was paired lets go as well. This Home Assistant
    keeps the token, to pair again without a code: as proof after the
    service let go, or as it is if the service was away and never did."""
    await hand_back(hass, entry.data.get(CONF_PIPELINE_AGENT), entry.data.get(CONF_PIPELINES_BEFORE) or {})
    client = MiraClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN], entry_signer(hass, entry)
    )
    try:
        await client.release_managed_config()
    except MiraError as err:
        _LOGGER.warning("The service still thinks Home Assistant manages its persons and rooms: %s", err)
    await _clean_up(client)
    try:
        await client.unpair()
    except MiraError as err:
        # A service with its token in mira.yaml, or one that is down: the
        # token kept below still holds then.
        _LOGGER.debug("The service did not let go: %s", err)
    remove_labels(hass)
    if entry.unique_id:
        await keep_rejoin(hass, entry.unique_id, entry.data[CONF_TOKEN])


async def async_unload_entry(hass: HomeAssistant, entry: MiraConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: MiraConfigEntry) -> None:
    """Apply changed options."""
    await hass.config_entries.async_reload(entry.entry_id)
