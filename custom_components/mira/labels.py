"""Mira's labels in Home Assistant, known by their ids, never their names.

A label's id is made once from the name it is created with and never
changes; entities store only the id. So each label is created under a fixed
seed name, which makes the id, and then gets its name and description in
Home Assistant's language. The user may rename it freely.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import label_registry as lr

# Mira's tasks: automations labelled with it (automations.py).
LABEL_TASKS = "mira"
# "Mira: nachfragen": Mira switches such an entity only after a yes; tasks
# never switch it. The service reads it from the entity registry itself.
LABEL_CONFIRM = "mira_confirm"
# "Mira: einmalig": an automation that runs once and is then removed by the
# service (docs/spec/scheduled-actions.md). Not a task, so it is not in the
# task list.
LABEL_ONCE = "mira_once"
# "Mira: Wecker": Mira's alarms (docs/spec/alarm.md). Not a task.
LABEL_ALARM = "mira_alarm"
# The labels the service puts on the automations it saves, and lists them by,
# by the word it names them with (mira/automation/label and list).
AUTOMATION_LABELS = {"tasks": LABEL_TASKS, "once": LABEL_ONCE, "alarm": LABEL_ALARM}
# "Mira: privater Bereich": an area whose conversations, threads and plans
# stay there, even for a known person. The service reads it from the area
# registry itself.
LABEL_PRIVATE = "mira_private"
# "Mira: nicht überwachen": an entity no group watch watches, and "Ist alles
# zu?" leaves out (docs/spec/group-watch.md, decision 5). The service sets it
# on the user's word; the blueprints' selection reads it by its id.
LABEL_DONT_WATCH = "mira_dont_watch"

# id: (seed name, icon, color, {language: (name, description)})
_LABELS: dict[str, tuple[str, str, str, dict[str, tuple[str, str]]]] = {
    LABEL_TASKS: (
        "Mira",
        "mdi:robot-happy-outline",
        "teal",
        {
            "de": ("Mira", "Aufgaben von Mira"),
            "en": ("Mira", "Mira's tasks"),
            "it": ("Mira", "Compiti di Mira"),
        },
    ),
    LABEL_CONFIRM: (
        "mira_confirm",
        "mdi:hand-back-right-outline",
        "orange",
        {
            "de": ("Mira: nachfragen", "Mira schaltet das erst, nachdem du es bestätigt hast."),
            "en": ("Mira: confirm first", "Mira only switches this after you confirmed."),
            "it": ("Mira: chiedi prima", "Mira lo comanda solo dopo che hai confermato."),
        },
    ),
    LABEL_ONCE: (
        "mira_once",
        "mdi:timer-sand",
        "blue",
        {
            "de": ("Mira: einmalig", "Läuft einmal und räumt sich dann auf (Schlaf-Timer)."),
            "en": ("Mira: once", "Runs once and then removes itself (sleep timer)."),
            "it": ("Mira: una volta", "Si esegue una volta e poi si elimina da sola (timer di spegnimento)."),
        },
    ),
    LABEL_ALARM: (
        "mira_alarm",
        "mdi:alarm",
        "blue",
        {
            "de": ("Mira: Wecker", "Ein Wecker, den Mira gestellt hat."),
            "en": ("Mira: alarm", "An alarm Mira set."),
            "it": ("Mira: sveglia", "Una sveglia impostata da Mira."),
        },
    ),
    LABEL_PRIVATE: (
        "mira_private",
        "mdi:door-closed-lock",
        "purple",
        {
            "de": ("Mira: privater Bereich", "Gespräche und Pläne aus diesem Bereich bleiben hier."),
            "en": ("Mira: private area", "Conversations and plans from this area stay here."),
            "it": ("Mira: area privata", "Le conversazioni e i piani di quest'area restano qui."),
        },
    ),
    LABEL_DONT_WATCH: (
        "mira_dont_watch",
        "mdi:eye-off-outline",
        "grey",
        {
            "de": ("Mira: nicht überwachen", "Mira lässt das in ihren Wächtern für Gruppen aus."),
            "en": ("Mira: don't watch", "Mira leaves this out of her group watches."),
            "it": ("Mira: non sorvegliare", "Mira lo esclude dalle sue sorveglianze di gruppo."),
        },
    ),
}


@callback
def ensure_label(hass: HomeAssistant, label_id: str) -> lr.LabelEntry:
    """The label with this id, created in Home Assistant's language if it
    is missing. An existing one is left as the user named it."""
    labels = lr.async_get(hass)
    if (label := labels.async_get_label(label_id)) is not None:
        return label
    seed, icon, color, texts = _LABELS[label_id]
    label = labels.async_create(seed, icon=icon, color=color)
    name, description = texts.get((hass.config.language or "en")[:2], texts["en"])
    return labels.async_update(label.label_id, name=name, description=description)


@callback
def ensure_labels(hass: HomeAssistant) -> None:
    for label_id in _LABELS:
        ensure_label(hass, label_id)


@callback
def remove_labels(hass: HomeAssistant) -> None:
    """Mira's labels go when she is removed (docs/spec/removal.md); Home
    Assistant takes each off whatever carries it. One the user deleted
    already is skipped."""
    labels = lr.async_get(hass)
    for label_id in _LABELS:
        if labels.async_get_label(label_id) is not None:
            labels.async_delete(label_id)
