"""ai_task.mira_<name>: Mira's models as Home Assistant's AI tasks
(docs/spec/decision-models.md and docs/spec/generation-tasks.md in
miraassist/mira-app).

One entity per entry of the status field ai_task_models, with the features of
its kind: a decision model answers ai_task.evaluate through the service's
POST /v1/evaluate, a generation model ai_task.generate_data through
POST /v1/generate."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import probatio
from homeassistant.components.ai_task import (
    AITaskEntity,
    AITaskEntityFeature,
    ChoiceAnswer,
    EvaluationAnswer,
    EvaluationTask,
    EvaluationTaskResult,
    GenDataTask,
    GenDataTaskResult,
    NoulAnswer,
    ScoreAnswer,
)
from homeassistant.components.conversation import ChatLog
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MiraConfigEntry
from .api import MiraError
from .coordinator import MiraCoordinator
from .entity import MiraEntity
from .signing import for_context

_LOGGER = logging.getLogger(__name__)

# The attachments a decision model reads: pictures (decision 14). Any other
# kind ends the task before anything is sent.
PICTURES = ("image/png", "image/jpeg", "image/webp")
# How much of an answer that does not read an error names.
_CUT = 200


KINDS = ("decision", "generation")


def _key(name: str, kind: str) -> str:
    """The unique id's key of a model, stable per entry, kind and name: a model
    whose kind changes is another entity."""
    return f"{kind}_model_{name}"


async def async_setup_entry(
    hass: HomeAssistant, entry: MiraConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """The entities follow the status: a model the status names gets its
    entity, one it no longer names (or names with another kind) is removed
    from the registry. A status without ai_task_models (a service older than
    them) names none. A failed update changes nothing: the entities are
    unavailable meanwhile."""
    coordinator = entry.runtime_data.coordinator
    shown: dict[tuple[str, str], AITaskEntity] = {}
    odd: set[str] = set()

    @callback
    def follow() -> None:
        if not coordinator.last_update_success or coordinator.data is None:
            return
        models = _models(coordinator.data.get("ai_task_models"), odd)
        new: list[AITaskEntity] = [
            (DecisionModelEntity if kind == "decision" else GenerationModelEntity)(coordinator, name)
            for name, kind in models
            if (name, kind) not in shown
        ]
        registry = er.async_get(hass)
        for named in [m for m in shown if m not in models]:
            entity = shown.pop(named)
            entity_id = registry.async_get_entity_id("ai_task", "mira", entity.unique_id)
            if entity_id:
                _LOGGER.info("Mira's %s model %s is gone from the status; %s is removed", named[1], named[0], entity_id)
                registry.async_remove(entity_id)
        for entity in new:
            shown[(entity.model_name, entity.kind)] = entity
        if new:
            async_add_entities(new)

    follow()
    entry.async_on_unload(coordinator.async_add_listener(follow))


def _models(models: Any, odd: set[str]) -> list[tuple[str, str]]:
    """The models in the status, each (name, kind). An entry that does not
    read (no object, no name, a kind Mira's integration does not know) is
    left out with a warning, once per entry; the others still tell the
    truth."""
    if models is None:
        return []
    if not isinstance(models, list):
        models = [models]
    out: list[tuple[str, str]] = []
    for model in models:
        name = model.get("name") if isinstance(model, dict) else None
        kind = model.get("kind") if isinstance(model, dict) else None
        if isinstance(name, str) and name and kind in KINDS:
            out.append((name, kind))
            continue
        text = json.dumps(model, default=str)[:_CUT]
        if text not in odd:
            odd.add(text)
            _LOGGER.warning("Mira's status names a model that does not read; it gets no entity: %s", text)
    return out


class DecisionModelEntity(MiraEntity, AITaskEntity):
    """One of Mira's decision models; it answers ai_task.evaluate."""

    # Attachments: Home Assistant refuses them before the entity is called
    # unless it says it takes them; pictures go to the decision model
    # (docs/spec/decision-models.md, decision 14), other files are refused here.
    _attr_supported_features = AITaskEntityFeature.EVALUATE | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    _attr_icon = "mdi:scale-balance"

    kind = "decision"

    def __init__(self, coordinator: MiraCoordinator, name: str) -> None:
        super().__init__(coordinator, _key(name, self.kind))
        # The model's own name from mira.yaml, not a translated one.
        self._attr_translation_key = None
        self._attr_name = name
        self.model_name = name

    async def _async_evaluate(self, task: EvaluationTask) -> EvaluationTaskResult:
        """The task to the service's POST /v1/evaluate: one request, the caller
        waits for it and for the service's request to the model."""
        for attachment in task.attachments or []:
            if attachment.mime_type not in PICTURES:
                raise HomeAssistantError(
                    f"Mira's decision model {self.model_name} reads only pictures (PNG, JPEG, WebP), "
                    f"not {attachment.mime_type} ({attachment.path.name})"
                )
        pictures = [{"mime_type": a.mime_type, "data": await self._read(a.path)} for a in task.attachments or []]
        body: dict[str, Any] = {
            "model": self.model_name,
            "task_name": task.name,
            "state": task.state,
            "questions": task.questions,
        }
        if pictures:
            body["pictures"] = pictures
        try:
            data = await self.coordinator.client.evaluate(body, on_behalf=for_context(self._context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira's decision model {self.model_name} did not answer: {err}") from err
        answers = data.get("answers") if isinstance(data, dict) else None
        if not isinstance(answers, dict):
            raise HomeAssistantError(f"Mira's decision model {self.model_name} answered without answers: {_cut(data)}")
        return EvaluationTaskResult(
            answers={
                q: _answer(self.model_name, q, question["type"], answers.get(q))
                for q, question in task.questions.items()
            }
        )

    async def _read(self, path: Any) -> str:
        """A picture's bytes in base64, read off the event loop."""
        try:
            data = await self.hass.async_add_executor_job(path.read_bytes)
        except OSError as err:
            raise HomeAssistantError(f"Mira cannot read the picture {path}: {err}") from err
        return base64.b64encode(data).decode()


class GenerationModelEntity(MiraEntity, AITaskEntity):
    """One of Mira's generation models; it answers ai_task.generate_data
    (docs/spec/generation-tasks.md). No attachments (decision 5): Home
    Assistant refuses a task with one before the entity is called."""

    _attr_supported_features = AITaskEntityFeature.GENERATE_DATA
    _attr_icon = "mdi:text-box-edit-outline"
    kind = "generation"

    def __init__(self, coordinator: MiraCoordinator, name: str) -> None:
        super().__init__(coordinator, _key(name, self.kind))
        self._attr_translation_key = None
        self._attr_name = name
        self.model_name = name

    async def _async_generate_data(self, task: GenDataTask, chat_log: ChatLog) -> GenDataTaskResult:
        """The task to the service's POST /v1/generate: one request, the caller
        waits for it and for the model's answer. A structure goes as a JSON
        schema, made as Home Assistant's own integrations make it."""
        body: dict[str, Any] = {"model": self.model_name, "task_name": task.name, "instructions": task.instructions}
        if task.structure is not None:
            body["structure"] = probatio.to_openapi(
                task.structure, custom_serializer=llm.selector_serializer, openapi_version="3.1.0"
            )
        try:
            data = await self.coordinator.client.generate(body, on_behalf=for_context(self._context))
        except MiraError as err:
            raise HomeAssistantError(f"Mira's model {self.model_name} did not answer: {err}") from err
        if not isinstance(data, dict) or "data" not in data:
            raise HomeAssistantError(f"Mira's model {self.model_name} answered without data: {_cut(data)}")
        return GenDataTaskResult(conversation_id=chat_log.conversation_id, data=data["data"])


def _cut(value: Any) -> str:
    return json.dumps(value, default=str)[:_CUT]


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _answer(model: str, question: str, kind: str, raw: Any) -> EvaluationAnswer:
    """One answer in Home Assistant's form; one that is missing or does not
    fit its question's type ends the task naming the question and the start
    of what came."""
    if isinstance(raw, dict) and raw.get("type") == kind:
        probabilities = raw.get("probabilities")
        if kind == "noul" and _number(raw.get("noul")):
            return NoulAnswer(noul=float(raw["noul"]))
        if (
            kind == "choice"
            and isinstance(raw.get("choice"), str)
            and isinstance(probabilities, dict)
            and all(isinstance(k, str) and _number(v) for k, v in probabilities.items())
        ):
            return ChoiceAnswer(choice=raw["choice"], probabilities={k: float(v) for k, v in probabilities.items()})
        if (
            kind == "score"
            and _number(raw.get("score"))
            and isinstance(probabilities, list)
            and all(_number(v) for v in probabilities)
        ):
            return ScoreAnswer(score=float(raw["score"]), probabilities=[float(v) for v in probabilities])
    raise HomeAssistantError(
        f"Mira's decision model {model} gave no readable {kind} answer to the question {question!r}: {_cut(raw)}"
    )
