"""A second reader nobody has measured yet (docs/lead.md, "A reader on
trial").

The setting `on_trial` names models of `frontier_models` that may give the
second reading of a person's message (`only_for` holds them to `reading`)
but whose reading counts for less until it is measured. What such a model and
the local one agree on is filed as a proposal that waits for a yes, never
started; what they differ on waits for a measured model, as with one reading.

Each such reading is kept in the lead's log. Once a measured model of another
family that is not paid for by the answer has room (the plans are back), it
reads the same message too, and how the two compare is said in the log: the
fields that differ, never the message. The first TRIALS of them are compared.
Whether the model then counts fully or goes is a person's change to the
settings, not this code's.
"""

from __future__ import annotations

import json

__all__ = ["FIELDS", "TRIALS", "Trials", "checked"]

TRIALS = 10
# What the lead acts on in a reading: two readings alike in these lead to the same.
FIELDS = ("intent", "kind", "repo")
RETRY_SECONDS = 1800


def checked(value, only_for: dict) -> tuple:
    """The setting `on_trial`, or ValueError: models `only_for` holds to `reading` alone, so none decides anything else."""
    if not isinstance(value, list) or not all(isinstance(m, str) and list(only_for.get(m, ())) == ["reading"] for m in value):
        raise ValueError('a list of models that `only_for` holds to ["reading"]')
    return tuple(value)


def _said(reading: dict | None) -> dict | None:
    return {field: reading[field] for field in FIELDS} if reading else None


class Trials:
    def __init__(self, lead, utc, parse):
        self.lead, self.utc, self._parse = lead, utc, parse
        self.waiting: dict = {}         # intake id: the reading not yet compared
        self.kept = self.compared = self.same = 0
        self._not_before = 0.0
        if lead.settings.on_trial:
            self._from_log()

    def answered(self) -> str:
        """The model on trial that gave this thread's last frontier answer, or ''."""
        model = self.lead.gateway.answered()[0]
        return model if model in self.lead.settings.on_trial else ""

    @staticmethod
    def agree(local: dict | None, frontier: dict | None, elsewhere: tuple) -> bool:
        """Both ask for the same work in the same repository, and not of a kind that has a path of its own (`elsewhere`)."""
        return bool(local and frontier and local["intent"] == frontier["intent"] == "request" and local["repo"]
                    and _said(local) == _said(frontier) and local["kind"] not in elsewhere)

    def keep(self, job, model: str, local: dict | None, frontier: dict | None, filed: bool) -> None:
        entry = {"intake_id": job.intake_id, "model": model, "text": job.text, "received_at": job.received_at,
                 "read_at": self.lead.clock(), "local": _said(local), "trial": _said(frontier)}
        self.lead.log.append(event="trial_reading", time=self.utc(self.lead.clock()), filed=filed, **entry)
        self.lead.log.say(event="trial_reading", result="agreed" if _said(local) == _said(frontier) else "split", model=model, filed=filed,
                          intake_id=job.intake_id)
        self._take(entry)

    def _take(self, entry: dict) -> None:
        if entry["intake_id"] in self.waiting or self.kept < TRIALS:
            self.kept += entry["intake_id"] not in self.waiting
            self.waiting[entry["intake_id"]] = entry

    def _from_log(self) -> None:
        try:
            with open(self.lead.settings.log_path, encoding="ascii") as handle:
                lines = [line for line in handle if '"trial_' in line]
        except (OSError, UnicodeDecodeError):
            return
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("intake_id"), str) or entry.get("model") not in self.lead.settings.on_trial:
                continue
            if entry.get("event") == "trial_reading" and isinstance(entry.get("text"), str) and isinstance(entry.get("received_at"), str) \
                    and isinstance(entry.get("read_at"), (int, float)):
                self._take({k: entry.get(k) for k in ("intake_id", "model", "text", "received_at", "read_at", "local", "trial")})
            elif entry.get("event") == "trial_compared" and self.waiting.pop(entry["intake_id"], None):
                self.compared += 1
                self.same += entry.get("differs") == []

    def compare(self) -> bool:
        """One kept reading beside a measured model's, when one has room that
        costs nothing by the answer. True when it was compared."""
        lead, gateway = self.lead, self.lead.gateway
        if not self.waiting or lead.clock() < self._not_before or gateway.next_is_paid("reading") or not gateway.other_family_has_room("reading"):
            return False
        entry = next(iter(self.waiting.values()))
        self._not_before = lead.clock() + RETRY_SECONDS
        repos = lead.repos()
        # As it was read then: "today" days later is another question.
        instructions, user = lead.reading_request(entry["text"], repos, entry["received_at"], entry["read_at"])
        answer = gateway.respond(instructions, user, intake_id=entry["intake_id"], purpose="reading", others=True)
        reading = self._parse(answer, lead.settings.kinds, repos or ()) if answer is not None else None
        if reading is None or not gateway.second_reading():
            return False
        self._not_before = 0.0
        measured, trial = _said(reading), entry["trial"] or {}
        differs = [field for field in FIELDS if measured[field] != trial.get(field)]
        del self.waiting[entry["intake_id"]]
        self.compared += 1
        self.same += not differs
        said = {"intake_id": entry["intake_id"], "model": entry["model"], "against": gateway.answered()[1], "differs": differs}
        lead.log.append(event="trial_compared", time=self.utc(lead.clock()), measured=measured, **said)
        lead.log.say(event="trial_reading", result="differs" if differs else "same", compared=self.compared, same=self.same, of=TRIALS,
                     intake_id=entry["intake_id"], model=entry["model"], against=lead.log.word(said["against"]), differs=differs)
        return True
