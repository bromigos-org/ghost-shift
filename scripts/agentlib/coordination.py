from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

NUDGE: Final = ("The owner asks you to move this ticket forward. Continue the authorized work and report concrete progress "
               "or the blocking requirement. Keep the ticket's acceptance, safety and approval constraints.")
_PREFIX: Final = r"(?:(?:please|can you|could you|go ahead and)\s+)?"
_TARGET: Final = r"GS-[1-9][0-9]{0,8}(?:\s*(?:,|and)\s*GS-[1-9][0-9]{0,8})*"
_SCOPE: Final = rf"(?:{_TARGET}|them|(?:all |the |all the )?(?:(?:stalled|blocked|waiting) )?(?:ghosts|agents|work))"
_NUDGE: Final = re.compile(_PREFIX + rf"(?:nudge|ping)\s+({_SCOPE})(?:\s+(?:and push them to move forward|to move forward|to keep working))?[.!]?", re.I)
_MESSAGE: Final = re.compile(_PREFIX + rf"(message|tell|steer|send a note to)\s+({_TARGET})\s*:\s*(\S[\s\S]{{0,1999}})", re.I)


@dataclass(frozen=True, slots=True)
class Command:
    kind: Literal["note", "steer"]
    scope: Literal["named", "open", "stalled"]
    targets: tuple[str, ...]
    text: str


def parse(text: str) -> Command | None:
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        return None
    text = text.strip()
    nudge = _NUDGE.fullmatch(text)
    if nudge:
        target = nudge[1]
        targets = tuple(dict.fromkeys(re.findall(r"GS-[1-9][0-9]{0,8}", target.upper())))
        scope = "named" if targets else "stalled" if re.search(r"stalled|blocked|waiting", target, re.I) else "open"
        return Command("note", scope, targets, NUDGE) if len(targets) <= 100 else None
    message = _MESSAGE.fullmatch(text)
    if message:
        targets = tuple(dict.fromkeys(re.findall(r"GS-[1-9][0-9]{0,8}", message[2].upper())))
        if len(targets) <= 100:
            return Command("steer" if message[1].lower() == "steer" else "note", "named", targets, message[3].strip())
    return None
