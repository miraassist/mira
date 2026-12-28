"""Mira's tasks as automations: the action rule, validation, admins only."""

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.mira.automations import NotAllowed, check_actions, validate

from .conftest import AGENT_URL

STATUS = {"pending_messages": 0, "quiet_mode": False}

TASK = {
    "alias": "Wasser",
    "triggers": [{"trigger": "time_pattern", "minutes": 15}],
    "actions": [
        {
            "action": "mira.assess",
            "data": {
                "goal": "Achte auf den Wasserverbrauch.",
                "data": [{"entity_id": "sensor.w", "view": "same_hour"}],
            },
        }
    ],
}


FORBIDDEN = {"domains": ["lock", "alarm_control_panel"], "entities": ["cover.garage"]}


async def house(hass):
    """Home Assistant with the actions a task uses, described as HA does,
    and a few things to reach: a scene, scripts, a group, an area, a device."""
    from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import MockConfigEntry

    for domain in ("light", "cover", "switch", "media_player", "lock", "alarm_control_panel"):
        assert await async_setup_component(hass, domain, {})
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "Abend", "entities": {"light.flur": "on"}},
                {"name": "Nacht", "entities": {"light.flur": "off", "lock.haustuer": "locked"}},
            ]
        },
    )
    assert await async_setup_component(
        hass,
        "script",
        {"script": {"kaffee": {"sequence": [{"delay": 1}]}, "geheim": {"sequence": [{"delay": 1}]}}},
    )
    async_expose_entity(hass, "conversation", "script.kaffee", True)
    assert await async_setup_component(
        hass, "group", {"group": {"aussen": {"entities": ["cover.garage", "light.hof"]}}}
    )
    # Actions that name no entities: they could switch anything.
    for domain, service in (("mqtt", "publish"), ("rest_command", "garage_auf"), ("conversation", "process")):
        hass.services.async_register(domain, service, lambda call: None)
    await hass.async_block_till_done()

    config = MockConfigEntry(domain="test")
    config.add_to_hass(hass)
    garage = dr.async_get(hass).async_get_or_create(config_entry_id=config.entry_id, identifiers={("test", "garage")})
    entities = er.async_get(hass)
    door = entities.async_get_or_create("cover", "test", "door", suggested_object_id="garage", device_id=garage.id)
    flur = ar.async_get(hass).async_create("Flur")
    for domain in ("light", "lock"):
        e = entities.async_get_or_create(domain, "test", f"flur_{domain}", suggested_object_id="flur")
        entities.async_update_entity(e.entity_id, area_id=flur.id)
    return {"garage": garage.id, "door": door.id, "flur": flur.id}


async def test_what_a_task_may_call(hass):
    ids = await house(hass)
    domains, entities = set(FORBIDDEN["domains"]), set(FORBIDDEN["entities"])
    allowed = [
        {"variables": {"x": 1}},
        {"action": "mira.decide", "data": {"question": "q"}, "response_variable": "d"},
        {"condition": "template", "value_template": "{{ d.answer }}"},
        {"action": "media_player.turn_on", "target": {"entity_id": "media_player.radio_bad"}},
        {"action": "notify.mobile_app_phone", "data": {"message": "Wasser läuft"}},
        {"action": "light.turn_on", "target": {"area_id": "bad"}},
        # The hall has a lock, but light.turn_on switches lights only.
        {"action": "light.turn_on", "target": {"area_id": ids["flur"]}},
        {"action": "cover.close_cover", "target": {"entity_id": "cover.rollo_wohnzimmer"}},
        {"if": [], "then": [{"action": "mira.assess", "data": {"goal": "g"}}], "else": [{"stop": "done"}]},
        # A script exposed to Assist, by its name or through script.turn_on.
        {"action": "script.kaffee"},
        {"action": "script.turn_on", "target": {"entity_id": "script.kaffee"}},
        {"scene": "scene.abend"},
        {"action": "scene.turn_on", "target": {"entity_id": "scene.abend"}},
    ]
    await check_actions(hass, allowed, domains, entities)
    for forbidden in (
        [{"action": "lock.unlock", "target": {"entity_id": "lock.haustuer"}}],
        [{"service": "alarm_control_panel.alarm_disarm"}],
        [{"action": "cover.open_cover", "target": {"entity_id": "cover.garage"}}],
        [{"action": "cover.open_cover", "target": {"area_id": "garage"}}],
        # A script not exposed to Assist.
        [{"action": "script.turn_on", "target": {"entity_id": "script.geheim"}}],
        [{"action": "script.geheim"}],
        [{"action": "shell_command.wipe"}],
        [{"action": "homeassistant.restart"}],
        [{"choose": [{"sequence": [{"action": "lock.unlock"}]}]}],
        [{"device_id": "abc", "domain": "lock", "type": "unlock"}],
    ):
        with pytest.raises(NotAllowed):
            await check_actions(hass, forbidden, domains, entities)


async def test_the_check_cannot_be_walked_around(hass):
    """A template, a nesting or a step the check does not know must not hide
    what it keeps out; and what is fine stays fine inside any nesting."""
    ids = await house(hass)
    domains, entities = set(FORBIDDEN["domains"]), set(FORBIDDEN["entities"])
    for sneaky in (
        [{"repeat": {"count": 2, "sequence": [{"action": "shell_command.x"}]}}],
        [{"action": "{{ 'shell' ~ '_command.x' }}"}],
        [{"service_template": "{{ 'lock.unlock' }}"}],
        [{"action": "light.turn_on", "target": {"entity_id": "{{ states('input_text.x') }}"}}],
        [{"action": "switch.turn_on", "target": {"entity_id": "all"}}],
        [{"event": "call_service", "event_data": {}}],
        [{"made_up_step": {"x": 1}}],
        [{"parallel": [{"sequence": [{"action": "lock.unlock"}]}]}],
        [{"if": [], "then": [{"repeat": {"while": [], "sequence": [{"action": "script.geheim"}]}}]}],
        [{"choose": ["not a dict"]}],
        "not a list of steps",
        # A scene sets the lock, applied or stored.
        [{"action": "scene.apply", "data": {"entities": {"lock.haustuer": "unlocked"}}}],
        [{"action": "scene.create", "data": {"scene_id": "x", "entities": {"cover.garage": "open"}}}],
        [{"action": "scene.turn_on", "target": {"entity_id": "scene.nacht"}}],
        [{"scene": "scene.nacht"}],
        # The target where Home Assistant takes it, not only under target.
        [{"action": "cover.open_cover", "entity_id": "cover.garage"}],
        [{"action": "cover.open_cover", "data_template": {"entity_id": "cover.garage"}}],
        [{"action": "cover.open_cover", "target": "{{ {'entity_id': 'cover.garage'} }}"}],
        [{"action": "cover.open_cover", "data": "{{ {'entity_id': 'cover.garage'} }}"}],
        # A group holding the garage door.
        [{"action": "cover.open_cover", "target": {"entity_id": "group.aussen"}}],
        # The garage door's device, by its entity's registry id, or the device itself.
        [{"device_id": ids["garage"], "domain": "cover", "entity_id": ids["door"], "type": "open"}],
        [{"action": "cover.open_cover", "target": {"device_id": ids["garage"]}}],
        # Actions that name no entities: anything could be behind them.
        [{"action": "mqtt.publish", "data": {"topic": "zigbee2mqtt/garage/set", "payload": "OPEN"}}],
        [{"action": "rest_command.garage_auf"}],
        [{"action": "conversation.process", "data": {"text": "Garage auf"}}],
        [{"action": "made_up.action"}],
        [{"device_id": ids["garage"], "domain": "zwave_js", "type": "set_value"}],
    ):
        with pytest.raises(NotAllowed):
            await check_actions(hass, sneaky, domains, {"switch.garage_tor", *entities})
    await check_actions(
        hass,
        [
            {"repeat": {"count": 2, "sequence": [{"action": "light.toggle", "target": {"entity_id": "light.flur"}}]}},
            {
                "parallel": [
                    {
                        "sequence": [
                            {"delay": "00:00:05"},
                            {"action": "notify.phone", "data": {"message": "{{ trigger.to_state.state }}"}},
                        ]
                    }
                ]
            },
            {"action": "mira.assess", "data": {"task": "{{ this.attributes.id }}", "goal": "g"}},
            {"scene": "scene.abend"},
            {"wait_for_trigger": [], "timeout": 5},
        ],
        domains,
        entities,
    )


async def test_validate_uses_home_assistant(hass):
    assert await async_setup_component(hass, "automation", {})
    assert await async_setup_component(hass, "light", {})
    await validate(hass, TASK)
    with pytest.raises(HomeAssistantError):
        await validate(hass, TASK | {"triggers": [{"trigger": "no_such_trigger"}]})
    with pytest.raises(HomeAssistantError):
        await validate(hass, TASK | {"actions": [{"action": "lock.unlock"}]}, FORBIDDEN)
    # Switching something harmless is the user's choice.
    await validate(
        hass, TASK | {"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.bad"}}]}, FORBIDDEN
    )


async def test_commands_for_admins(hass, aioclient_mock, entry, hass_ws_client, hass_read_only_access_token):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    assert await async_setup_component(hass, "automation", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # An admin may (the default test client is one).
    admin = await hass_ws_client(hass)
    await admin.send_json_auto_id({"type": "mira/automation/validate", "config": TASK})
    msg = await admin.receive_json()
    assert msg["success"] and msg["result"] == {"valid": True}
    await admin.send_json_auto_id(
        {
            "type": "mira/automation/validate",
            "config": TASK | {"actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.tuer"}}]},
            "forbidden": FORBIDDEN,
        }
    )
    msg = await admin.receive_json()
    assert msg["result"]["valid"] is False and "lock.unlock" in msg["result"]["error"]

    # A user without admin rights may not.
    other = await hass_ws_client(hass, hass_read_only_access_token)
    await other.send_json_auto_id({"type": "mira/automation/list"})
    msg = await other.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "unauthorized"


async def test_labels_by_id_in_home_assistants_language(hass):
    """Mira knows her labels by id; their names follow HA's language and
    may be renamed without breaking anything."""
    from homeassistant.helpers import label_registry as lr

    from custom_components.mira.labels import LABEL_CONFIRM, LABEL_PRIVATE, LABEL_TASKS, ensure_labels

    hass.config.language = "de"
    ensure_labels(hass)
    labels = lr.async_get(hass)
    assert labels.async_get_label(LABEL_CONFIRM).name == "Mira: nachfragen"
    assert labels.async_get_label(LABEL_TASKS).description == "Aufgaben von Mira"
    labels.async_update(LABEL_CONFIRM, name="Vorsicht")
    ensure_labels(hass)
    assert labels.async_get_label(LABEL_CONFIRM).name == "Vorsicht"
    assert labels.async_get_label(LABEL_PRIVATE).name == "Mira: privater Bereich"
    assert len(labels.labels) == 6  # Mira, nachfragen, einmalig, Wecker, privater Bereich, nicht überwachen


async def test_a_task_may_not_switch_what_is_labelled_confirm(hass):
    from homeassistant.helpers import entity_registry as er

    from custom_components.mira.labels import LABEL_CONFIRM, ensure_labels

    assert await async_setup_component(hass, "automation", {})
    assert await async_setup_component(hass, "switch", {})
    ensure_labels(hass)
    registry = er.async_get(hass)
    pump = registry.async_get_or_create("switch", "test", "pump", suggested_object_id="pumpe")
    registry.async_update_entity(pump.entity_id, labels={LABEL_CONFIRM})
    task = TASK | {"actions": [{"action": "switch.turn_on", "target": {"entity_id": pump.entity_id}}]}
    with pytest.raises(NotAllowed):
        await validate(hass, task)


async def test_AE07_a_target_is_read_as_home_assistant_reads_it(hass):
    from homeassistant.helpers import entity_registry as er

    ids = await house(hass)
    domains, entities = set(FORBIDDEN["domains"]), set(FORBIDDEN["entities"])
    for sneaky in (
        {"action": "cover.open_cover", "target": {"entity_id": ids["door"]}},
        {"action": "cover.open_cover", "entity_id": [ids["door"]]},
        {"action": "cover.open_cover", "target": {"entity_id": "cover.GARAGE"}},
        {"action": "cover.open_cover", "data": {"{{ 'entity_id' }}": "cover.garage"}},
        {"action": "cover.open_cover", "target": {"{{ 'entity_id' }}": "cover.garage"}},
        {"action": "script.turn_on", "target": {"entity_id": "Script.Geheim"}},
        {"scene": "Scene.Nacht"},
        # An id Home Assistant does not know.
        {"action": "cover.open_cover", "target": {"entity_id": "0123456789abcdef0123456789abcdef"}},
    ):
        with pytest.raises(NotAllowed):
            await check_actions(hass, [sneaky], domains, entities)
    light = er.async_get(hass).async_get("light.flur").id
    fine = [
        {"action": "light.turn_on", "target": {"entity_id": light}},
        {"action": "light.turn_on", "target": {"entity_id": "Light.Flur"}},
        {"scene": "Scene.Abend"},
        # A template in a key that names no target, deeper in the data.
        {"action": "notify.phone", "data": {"message": "x", "data": {"{{ 'tag' }}": "y"}}},
    ]
    await check_actions(hass, fine, domains, entities)


async def test_AE08_all_is_every_entity_of_the_actions_domain(hass):
    from homeassistant.components.homeassistant.exposed_entities import async_expose_entity

    await house(hass)
    # Nothing else is protected here: what refuses is what "all" reaches.
    domains, entities = {"lock"}, set()
    scripts = {"action": "script.turn_on", "target": {"entity_id": "all"}}
    with pytest.raises(NotAllowed, match=r"script\.geheim"):
        await check_actions(hass, [scripts], domains, entities)
    for everything in ("all", "ALL"):
        with pytest.raises(NotAllowed, match=r"lock\.haustuer"):
            await check_actions(
                hass, [{"action": "scene.turn_on", "target": {"entity_id": everything}}], domains, entities
            )
    with pytest.raises(NotAllowed):
        await check_actions(
            hass, [{"action": "cover.open_cover", "target": {"entity_id": "ALL"}}], domains, {"cover.garage"}
        )
    await check_actions(hass, [{"action": "light.turn_off", "target": {"entity_id": "all"}}], domains, entities)
    async_expose_entity(hass, "conversation", "script.geheim", True)
    await check_actions(hass, [scripts], domains, entities)


async def test_AE09_an_integrations_own_action_on_an_area_counts_every_entity(hass):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.service import async_set_service_schema

    ids = await house(hass)
    domains, entities = set(FORBIDDEN["domains"]), set(FORBIDDEN["entities"])
    kitchen = ar.async_get(hass).async_create("Küche").id
    registry = er.async_get(hass)
    lamp = registry.async_get_or_create("light", "test", "kitchen_light", suggested_object_id="kueche")
    registry.async_update_entity(lamp.entity_id, area_id=kitchen)
    hass.services.async_register("nuki", "lock_n_go", lambda call: None)
    async_set_service_schema(
        hass, "nuki", "lock_n_go", {"target": {"entity": [{"integration": "nuki", "domain": ["lock"]}]}, "fields": {}}
    )
    for target in ({"area_id": ids["flur"]}, {"device_id": ids["garage"]}, {"entity_id": "all"}):
        with pytest.raises(NotAllowed, match="name the entities"):
            await check_actions(hass, [{"action": "nuki.lock_n_go", "target": target}], domains, entities)
    fine = [
        {"action": "nuki.lock_n_go", "target": {"area_id": kitchen}},
        {"action": "light.turn_on", "target": {"area_id": ids["flur"]}},
    ]
    await check_actions(hass, fine, domains, entities)


# --- Changing the household's tasks (docs/spec/tasks-editing.md) ---------------------------------------

HOUSEHOLD = {
    "id": "abendlicht",
    "alias": "Abendlicht Wohnzimmer",
    # Triggers without timers: the test framework stops at lingering ones.
    "triggers": [{"trigger": "state", "entity_id": "sun.sun", "to": "below_horizon"}],
    "actions": [
        {"action": "light.turn_on", "target": {"entity_id": "light.wohnzimmer"}},
        {"action": "lock.unlock", "target": {"entity_id": "lock.haustuer"}},
    ],
}


async def editor_house(hass, tmp_path):
    """Home Assistant whose configuration includes automations.yaml, with one
    household task the editor saved, one of Mira's, and one from YAML."""
    from homeassistant.helpers import entity_registry as er
    from homeassistant.util.yaml import dump

    from custom_components.mira.automations import _label
    from custom_components.mira.labels import LABEL_TASKS, ensure_labels

    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text(
        "automation editor: !include automations.yaml\n"
        "automation yaml:\n"
        "  - alias: Aus YAML\n"
        "    triggers: [{trigger: state, entity_id: sun.sun, to: above_horizon}]\n"
        "    actions: [{action: light.turn_off, target: {entity_id: light.wohnzimmer}}]\n"
    )
    # Mira's own task, as the agent saved it through Home Assistant's API.
    mira_task = {"id": "mira_wasser"} | TASK | {"triggers": HOUSEHOLD["triggers"]}
    (tmp_path / "automations.yaml").write_text(dump([HOUSEHOLD, mira_task]))
    for domain in ("light", "lock"):
        assert await async_setup_component(hass, domain, {})
    ensure_labels(hass)
    from homeassistant import config as conf_util

    assert await async_setup_component(hass, "automation", await conf_util.async_hass_config_yaml(hass))
    await hass.async_block_till_done()
    entities = er.async_get(hass)
    household = entities.async_get_entity_id("automation", "automation", "abendlicht")
    # Home Assistant (2026.12) refuses a label that is not in its registry.
    from homeassistant.helpers import label_registry as lr

    assert lr.async_get(hass).async_create("Licht").label_id == "licht"
    entities.async_update_entity(household, labels={"licht"})
    mira = entities.async_get_entity_id("automation", "automation", "mira_wasser")
    _label(hass, mira, LABEL_TASKS)
    return household, mira


async def test_AE01_mira_reads_a_task_the_editor_saved(hass, tmp_path):
    from custom_components.mira.automations import get_task

    household, _ = await editor_house(hass, tmp_path)
    got = await get_task(hass, household)
    assert got["id"] == "abendlicht" and got["config"]["triggers"] == HOUSEHOLD["triggers"]
    assert got["config"]["actions"] == HOUSEHOLD["actions"]


async def test_AE02_a_task_from_yaml_is_not_editable(hass, tmp_path):
    from custom_components.mira.automations import NotEditable, get_task

    await editor_house(hass, tmp_path)
    with pytest.raises(NotEditable):
        await get_task(hass, "automation.aus_yaml")


async def test_AE03_saving_a_household_task_keeps_its_labels(hass, tmp_path, hass_client):
    """The agent saves a changed household task through Home Assistant's
    config API and labels nothing (docs/spec/hacs-default.md, 3): its labels
    stay as they are."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.mira.labels import LABEL_TASKS

    household, _ = await editor_house(hass, tmp_path)
    assert await async_setup_component(hass, "config", {})
    changed = HOUSEHOLD | {"triggers": [HOUSEHOLD["triggers"][0] | {"for": "00:30:00"}]}
    client = await hass_client()
    resp = await client.post("/api/config/automation/config/abendlicht", json=changed)
    assert resp.status == 200
    await hass.services.async_call("automation", "reload", {"id": "abendlicht"}, blocking=True)
    entry = er.async_get(hass).async_get(household)
    assert entry.labels == {"licht"} and LABEL_TASKS not in entry.labels
    assert hass.states.get(household).attributes["id"] == "abendlicht"


async def test_HD22_reading_automation_data_needs_an_admin(
    hass, aioclient_mock, entry, hass_ws_client, hass_read_only_access_token
):
    """The agent's commands are for admins only; Mira works with the owner's
    token (docs/spec/hacs-default.md, 3)."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    assert await async_setup_component(hass, "automation", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    other = await hass_ws_client(hass, hass_read_only_access_token)
    for command in (
        {"type": "mira/automation/list"},
        {"type": "mira/automation/get", "entity_id": "automation.x"},
        {"type": "mira/automation/validate", "config": TASK},
        {"type": "mira/automation/label", "automation_id": "x"},
        {"type": "mira/automation/list", "label": "once"},
        {"type": "mira/agent/done", "call_id": "c", "agent": "a", "status": "done"},
    ):
        await other.send_json_auto_id(command)
        msg = await other.receive_json()
        assert not msg["success"] and msg["error"]["code"] == "unauthorized", command


async def test_HD23_the_label_marks_a_saved_automation_as_miras(hass, tmp_path, aioclient_mock, entry, hass_ws_client):
    from homeassistant.helpers import entity_registry as er

    from custom_components.mira.labels import LABEL_ONCE

    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    household, _ = await editor_house(hass, tmp_path)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "mira/automation/label", "automation_id": "abendlicht", "label": "once"})
    msg = await client.receive_json()
    assert msg["success"] and msg["result"] == {"entity_id": household}
    assert er.async_get(hass).async_get(household).labels == {"licht", LABEL_ONCE}
    await client.send_json_auto_id({"type": "mira/automation/label", "automation_id": "nicht_da"})
    msg = await client.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "not_found"


async def test_an_alarm_is_labelled_and_listed_by_its_label(hass, tmp_path, aioclient_mock, entry, hass_ws_client):
    """docs/spec/alarm.md: the service labels its alarm "alarm" and lists
    Mira's automations by that label; the tasks' list stays without it."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.mira.labels import LABEL_ALARM

    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    household, mira = await editor_house(hass, tmp_path)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "mira/automation/label", "automation_id": "abendlicht", "label": "alarm"})
    assert (await client.receive_json())["success"]
    assert LABEL_ALARM in er.async_get(hass).async_get(household).labels

    await client.send_json_auto_id({"type": "mira/automation/list", "label": "alarm"})
    listed = (await client.receive_json())["result"]["automations"]
    assert [a["entity_id"] for a in listed] == [household] and listed[0]["config"]["id"] == "abendlicht"
    await client.send_json_auto_id({"type": "mira/automation/list"})
    assert [a["entity_id"] for a in (await client.receive_json())["result"]["automations"]] == [mira]
    await client.send_json_auto_id({"type": "mira/automation/list", "label": "nope"})
    assert not (await client.receive_json())["success"]


async def test_AE04_the_list_with_all_names_every_task(hass, tmp_path, aioclient_mock, entry, hass_ws_client):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    household, mira = await editor_house(hass, tmp_path)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "mira/automation/list", "all": True})
    found = {a["entity_id"]: a for a in (await client.receive_json())["result"]["automations"]}
    assert found[household]["editable"] and found[household]["name"] == "Abendlicht Wohnzimmer"
    assert found[household]["labels"] == ["licht"]
    assert found[mira]["editable"] and not found["automation.aus_yaml"]["editable"]

    await client.send_json_auto_id({"type": "mira/automation/list"})
    assert [a["entity_id"] for a in (await client.receive_json())["result"]["automations"]] == [mira]

    await client.send_json_auto_id({"type": "mira/automation/get", "entity_id": "automation.aus_yaml"})
    msg = await client.receive_json()
    assert not msg["success"] and msg["error"]["code"] == "not_editable"


async def test_AE05_checking_a_change_knows_the_task_before(hass, tmp_path, aioclient_mock, entry, hass_ws_client):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    await editor_house(hass, tmp_path)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    changed = HOUSEHOLD | {"triggers": [HOUSEHOLD["triggers"][0] | {"for": "00:30:00"}]}

    # The unlock was there before: the change is fine.
    await client.send_json_auto_id(
        {"type": "mira/automation/validate", "config": changed, "forbidden": FORBIDDEN, "automation_id": "abendlicht"}
    )
    assert (await client.receive_json())["result"] == {"valid": True}
    # Without the task it is checked as new, and the unlock is refused.
    await client.send_json_auto_id({"type": "mira/automation/validate", "config": changed, "forbidden": FORBIDDEN})
    assert (await client.receive_json())["result"]["valid"] is False


# A blueprint as the community writes them: what it does is an input.
ANY_ACTION = """blueprint:
  name: Beliebige Aktion
  domain: automation
  input:
    when:
      selector:
        time: {}
    what:
      selector:
        action: {}
triggers:
  - trigger: time
    at: !input when
actions: !input what
"""


async def test_AE06_a_blueprints_actions_are_checked_as_home_assistant_fills_them_in(hass, tmp_path, monkeypatch):
    """A task from a blueprint has no actions of its own: the rule checks the
    ones Home Assistant fills in from the blueprint and its inputs, for a new
    task and for a change."""
    await house(hass)
    folder = tmp_path / "blueprints" / "automation" / "community"
    folder.mkdir(parents=True)
    (folder / "any_action.yaml").write_text(ANY_ACTION)
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    assert await async_setup_component(hass, "automation", {})
    await hass.async_block_till_done()

    def task(*actions):
        return {
            "alias": "Morgens",
            "use_blueprint": {
                "path": "community/any_action.yaml",
                "input": {"when": "07:00:00", "what": list(actions)},
            },
        }

    light = {"action": "light.turn_on", "target": {"entity_id": "light.bad"}}
    unlock = {"action": "lock.unlock", "target": {"entity_id": "lock.haustuer"}}
    await validate(hass, task(light), FORBIDDEN)
    with pytest.raises(NotAllowed, match="lock.unlock"):
        await validate(hass, task(unlock), FORBIDDEN)
    # A template is refused as in any task.
    with pytest.raises(NotAllowed):
        await validate(hass, task({"action": "{{ 'lock.unlock' }}"}), FORBIDDEN)
    # A change that only turns the input into an unlock is refused; an unlock
    # the task had before stays, as in a task without a blueprint.
    with pytest.raises(NotAllowed, match="lock.unlock"):
        await validate(hass, task(light, unlock), FORBIDDEN, task(light))
    await validate(hass, task(light, unlock), FORBIDDEN, task(unlock))
    # A blueprint that is not there cannot be checked.
    with pytest.raises(HomeAssistantError):
        await validate(hass, task(light) | {"use_blueprint": {"path": "community/none.yaml", "input": {}}}, FORBIDDEN)
