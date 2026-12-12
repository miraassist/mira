"""Mira's models as ai_task entities (docs/spec/decision-models.md and
docs/spec/generation-tasks.md in miraassist/mira-app; DM-54 to DM-57, GT-20
to GT-23)."""

import base64
from datetime import timedelta

import pytest
from homeassistant.components.ai_task import AITaskEntityFeature, EvaluationTask
from homeassistant.components.ai_task.const import DATA_COMPONENT
from homeassistant.components.conversation import Attachment
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from .conftest import AGENT_URL

JEV = "ai_task.mira_jev"
STATUS = {"pending_messages": 0, "quiet_mode": False}
JEV_MODEL = {"name": "jev", "model": "typesafe/jev", "privacy": "cloud", "kind": "decision"}
EVALUATE = f"{AGENT_URL}/v1/evaluate"


async def _setup(hass, entry, aioclient_mock, status):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=status)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _next_status(hass, aioclient_mock, **kwargs):
    """The coordinator's next poll reads this status (or this failure)."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{AGENT_URL}/v1/status", **kwargs)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()


def _sent(aioclient_mock):
    return [c[2] for c in aioclient_mock.mock_calls if str(c[1]) == EVALUATE]


async def test_dm54_each_decision_model_is_an_ai_task_entity(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    state = hass.states.get(JEV)
    assert state is not None
    assert (
        state.attributes[ATTR_SUPPORTED_FEATURES]
        == AITaskEntityFeature.EVALUATE | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )
    assert state.attributes["friendly_name"] == "Mira jev"
    assert er.async_get(hass).async_get(JEV).unique_id == f"{entry.entry_id}_decision_model_jev"


async def test_dm55_entities_follow_the_status(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    registry = er.async_get(hass)
    assert registry.async_get(JEV) is not None

    await _next_status(hass, aioclient_mock, json=STATUS | {"ai_task_models": []})
    assert registry.async_get(JEV) is None
    assert hass.states.get(JEV) is None

    perplexity = {"name": "perplexity", "model": "perplexity/decider", "privacy": "cloud", "kind": "decision"}
    await _next_status(hass, aioclient_mock, json=STATUS | {"ai_task_models": [perplexity]})
    assert hass.states.get("ai_task.mira_perplexity") is not None
    assert registry.async_get(JEV) is None


async def test_dm56_an_older_service_gives_no_entities(hass, aioclient_mock, entry, caplog):
    await _setup(hass, entry, aioclient_mock, STATUS)
    assert hass.states.async_entity_ids("ai_task") == []
    assert "Error" not in caplog.text and "Traceback" not in caplog.text


async def test_dm57_an_error_of_the_service_reaches_the_caller(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    aioclient_mock.post(EVALUATE, status=502, json={"error": "the decision model refuses Mira's key: key refused"})
    with pytest.raises(HomeAssistantError, match="the decision model refuses Mira's key: key refused"):
        await hass.services.async_call(
            "ai_task",
            "evaluate",
            {
                "entity_id": JEV,
                "task_name": "door",
                "state": "the front door is open",
                "questions": {"open": {"type": "noul", "instructions": "Is the door open?"}},
            },
            blocking=True,
            return_response=True,
        )


async def test_a_failed_update_leaves_the_entities_unavailable(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    await _next_status(hass, aioclient_mock, exc=TimeoutError())
    assert hass.states.get(JEV).state == STATE_UNAVAILABLE
    assert er.async_get(hass).async_get(JEV) is not None


async def test_an_entry_that_does_not_read_gets_no_entity(hass, aioclient_mock, entry, caplog):
    await _setup(
        hass,
        entry,
        aioclient_mock,
        STATUS | {"ai_task_models": [42, {"model": "x"}, {"name": "odd", "kind": "judge"}, JEV_MODEL]},
    )
    assert hass.states.async_entity_ids("ai_task") == [JEV]
    assert "does not read" in caplog.text and "42" in caplog.text


async def test_the_three_answer_types_and_the_task_sent(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    questions = {
        "open": {"type": "noul", "instructions": "Is the door open?"},
        "room": {"type": "choice", "instructions": "Which room?", "criteria": {"kitchen": "K", "hall": "H"}},
        "risk": {"type": "score", "instructions": "How risky?", "criteria": ["low", "mid", "high"]},
    }
    aioclient_mock.post(
        EVALUATE,
        json={
            "answers": {
                "open": {"type": "noul", "noul": 0.98},
                "room": {"type": "choice", "choice": "hall", "probabilities": {"hall": 0.75, "kitchen": 0.25}},
                "risk": {"type": "score", "score": 1.67, "probabilities": [0, 0.33, 0.67]},
            }
        },
    )
    result = await hass.services.async_call(
        "ai_task",
        "evaluate",
        {"entity_id": JEV, "task_name": "door", "state": {"door": "open"}, "questions": questions},
        blocking=True,
        return_response=True,
    )
    assert result == {
        "answers": {
            "open": {"type": "noul", "noul": 0.98},
            "room": {"type": "choice", "choice": "hall", "probabilities": {"hall": 0.75, "kitchen": 0.25}},
            "risk": {"type": "score", "score": 1.67, "probabilities": [0.0, 0.33, 0.67]},
        }
    }
    assert _sent(aioclient_mock) == [
        {"model": "jev", "task_name": "door", "state": {"door": "open"}, "questions": questions}
    ]


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"open": {"type": "choice", "choice": "yes", "probabilities": {"yes": 1.0}}},
        {"open": {"type": "noul", "noul": "sure"}},
    ],
)
async def test_an_answer_that_does_not_read_names_the_question(hass, aioclient_mock, entry, answers):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    aioclient_mock.post(EVALUATE, json={"answers": answers})
    with pytest.raises(HomeAssistantError, match="question 'open'"):
        await hass.services.async_call(
            "ai_task",
            "evaluate",
            {
                "entity_id": JEV,
                "task_name": "door",
                "state": "open",
                "questions": {"open": {"type": "noul", "instructions": "Is the door open?"}},
            },
            blocking=True,
            return_response=True,
        )


def _entity(hass):
    return hass.data[DATA_COMPONENT].get_entity(JEV)


async def test_a_picture_is_sent_in_base64_with_its_type(hass, aioclient_mock, entry, tmp_path):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    picture = tmp_path / "door.jpg"
    picture.write_bytes(b"\xff\xd8\xff picture")
    aioclient_mock.post(EVALUATE, json={"answers": {"open": {"type": "noul", "noul": 0.1}}})
    task = EvaluationTask(
        name="door",
        questions={"open": {"type": "noul", "instructions": "Is the door open?"}},
        attachments=[Attachment(media_content_id="media-source://camera/x", mime_type="image/jpeg", path=picture)],
    )
    result = await _entity(hass).internal_async_evaluate(task)
    assert result.answers["open"].noul == 0.1
    [sent] = _sent(aioclient_mock)
    assert sent["pictures"] == [{"mime_type": "image/jpeg", "data": base64.b64encode(b"\xff\xd8\xff picture").decode()}]
    assert sent["state"] is None


async def test_a_pdf_is_refused_naming_its_type_and_nothing_is_sent(hass, aioclient_mock, entry, tmp_path):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [JEV_MODEL]})
    picture, pdf = tmp_path / "door.png", tmp_path / "bill.pdf"
    picture.write_bytes(b"png")
    pdf.write_bytes(b"%PDF")
    task = EvaluationTask(
        name="door",
        questions={"open": {"type": "noul", "instructions": "Is the door open?"}},
        attachments=[
            Attachment(media_content_id="media-source://x/1", mime_type="image/png", path=picture),
            Attachment(media_content_id="media-source://x/2", mime_type="application/pdf", path=pdf),
        ],
    )
    with pytest.raises(HomeAssistantError, match="application/pdf"):
        await _entity(hass).internal_async_evaluate(task)
    assert _sent(aioclient_mock) == []


SMART = "ai_task.mira_smart"
SMART_MODEL = {"name": "smart", "model": "gemini-flash", "privacy": "cloud", "kind": "generation"}
GENERATE = f"{AGENT_URL}/v1/generate"


def _generated(aioclient_mock):
    return [c[2] for c in aioclient_mock.mock_calls if str(c[1]) == GENERATE]


async def test_gt20_each_model_is_an_entity_with_the_features_of_its_kind(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [SMART_MODEL, JEV_MODEL]})
    assert hass.states.get(SMART).attributes[ATTR_SUPPORTED_FEATURES] == AITaskEntityFeature.GENERATE_DATA
    assert (
        hass.states.get(JEV).attributes[ATTR_SUPPORTED_FEATURES]
        == AITaskEntityFeature.EVALUATE | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )
    assert er.async_get(hass).async_get(SMART).unique_id == f"{entry.entry_id}_generation_model_smart"


async def test_gt21_home_assistants_structure_goes_as_a_json_schema(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [SMART_MODEL]})
    aioclient_mock.post(GENERATE, json={"data": {"title": "Tor offen"}})
    result = await hass.services.async_call(
        "ai_task",
        "generate_data",
        {
            "entity_id": SMART,
            "task_name": "garage",
            "instructions": "Give a title.",
            "structure": {"title": {"selector": {"text": {}}, "required": True}},
        },
        blocking=True,
        return_response=True,
    )
    assert result["data"] == {"title": "Tor offen"}
    [sent] = _generated(aioclient_mock)
    assert sent["model"] == "smart" and sent["task_name"] == "garage" and sent["instructions"] == "Give a title."
    assert sent["structure"]["type"] == "object"
    assert sent["structure"]["properties"]["title"]["type"] == "string"
    assert sent["structure"]["required"] == ["title"]


async def test_gt21_without_a_structure_the_text(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [SMART_MODEL]})
    aioclient_mock.post(GENERATE, json={"data": "Das Tor ist offen."})
    result = await hass.services.async_call(
        "ai_task",
        "generate_data",
        {"entity_id": SMART, "task_name": "garage", "instructions": "Write a notice."},
        blocking=True,
        return_response=True,
    )
    assert result["data"] == "Das Tor ist offen."
    assert result["conversation_id"]
    [sent] = _generated(aioclient_mock)
    assert "structure" not in sent


async def test_gt22_a_task_with_attachments_is_refused_by_home_assistant(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [SMART_MODEL]})
    with pytest.raises(HomeAssistantError) as refused:
        await hass.services.async_call(
            "ai_task",
            "generate_data",
            {
                "entity_id": SMART,
                "task_name": "garage",
                "instructions": "Describe it.",
                "attachments": [
                    {"media_content_id": "media-source://camera/camera.door", "media_content_type": "image/jpeg"}
                ],
            },
            blocking=True,
            return_response=True,
        )
    assert refused.value.translation_key == "attachments_not_supported"
    assert _generated(aioclient_mock) == []


async def test_gt23_an_error_of_the_service_reaches_the_caller(hass, aioclient_mock, entry):
    await _setup(hass, entry, aioclient_mock, STATUS | {"ai_task_models": [SMART_MODEL]})
    aioclient_mock.post(GENERATE, status=502, json={"error": "the model refuses Mira's key: key refused"})
    with pytest.raises(HomeAssistantError, match="the model refuses Mira's key: key refused"):
        await hass.services.async_call(
            "ai_task",
            "generate_data",
            {"entity_id": SMART, "task_name": "garage", "instructions": "Write a notice."},
            blocking=True,
            return_response=True,
        )
