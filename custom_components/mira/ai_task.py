"""ai_task.mira_<name>: Mira's decision models as Home Assistant's decision
tasks (docs/spec/decision-models.md in miraassist/mira-app, Mira's decision
models in Home Assistant, decision 11).

One entity per entry of the status field decision_models; ai_task.evaluate on
it is sent to the service's POST /v1/evaluate and answered in Home
Assistant's form."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

from homeassistant.components.ai_task import (
    AITaskEntity,
    AITaskEntityFeature,
    ChoiceAnswer,
    EvaluationAnswer,
    EvaluationTask,
    EvaluationTaskResult,
    NoulAnswer,
    ScoreAnswer,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MiraConfigEntry
from .api import MiraError
from .coordinator import MiraCoordinator
from .entity import MiraEntity

_LOGGER = logging.getLogger(__name__)

# The attachments a decision model reads: pictures (decision 14). Any other
# kind ends the task before anything is sent.
PICTURES = ("image/png", "image/jpeg", "image/webp")
# How much of an answer that does not read an error names.
_CUT = 200


def _key(name: str) -> str:
    """The unique id's key of a decision model, stable per entry and name."""
    return f"decision_model_{name}"


async def async_setup_entry(
    hass: HomeAssistant, entry: MiraConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """The entities follow the status: a decision model the status names
    gets its entity, one it no longer names is removed from the registry. A
    status without decision_models (a service older than them) names none. A
    failed update changes nothing: the entities are unavailable meanwhile."""
    coordinator = entry.runtime_data.coordinator
    shown: dict[str, DecisionModelEntity] = {}
    odd: set[str] = set()

    @callback
    def follow() -> None:
        if not coordinator.last_update_success or coordinator.data is None:
            return
        names = _names(coordinator.data.get("decision_models"), odd)
        new = [DecisionModelEntity(coordinator, name) for name in names if name not in shown]
        registry = er.async_get(hass)
        for name in [n for n in shown if n not in names]:
            entity = shown.pop(name)
            entity_id = registry.async_get_entity_id("ai_task", "mira", entity.unique_id)
            if entity_id:
                _LOGGER.info("Mira's decision model %s is gone from the status; %s is removed", name, entity_id)
                registry.async_remove(entity_id)
        for entity in new:
            shown[entity.model_name] = entity
        if new:
            async_add_entities(new)

    follow()
    entry.async_on_unload(coordinator.async_add_listener(follow))


def _names(models: Any, odd: set[str]) -> list[str]:
    """The names of the decision models in the status. An entry that does not
    read (no object, no name) is left out with a warning, once per entry; the
    others still tell the truth."""
    if models is None:
        return []
    if not isinstance(models, list):
        models = [models]
    names: list[str] = []
    for model in models:
        name = model.get("name") if isinstance(model, dict) else None
        if isinstance(name, str) and name:
            names.append(name)
            continue
        text = json.dumps(model, default=str)[:_CUT]
        if text not in odd:
            odd.add(text)
            _LOGGER.warning("Mira's status names a decision model that does not read; it gets no entity: %s", text)
    return names


class DecisionModelEntity(MiraEntity, AITaskEntity):
    """One of Mira's decision models; it answers ai_task.evaluate."""

    # Attachments: Home Assistant refuses them before the entity is called
    # unless it says it takes them; pictures go to the decision model
    # (docs/spec/decision-models.md, decision 14), other files are refused here.
    _attr_supported_features = AITaskEntityFeature.EVALUATE | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    _attr_icon = "mdi:scale-balance"

    def __init__(self, coordinator: MiraCoordinator, name: str) -> None:
        super().__init__(coordinator, _key(name))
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
            data = await self.coordinator.client.evaluate(body)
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
