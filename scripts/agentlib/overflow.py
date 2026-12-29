"""Offline eligibility for a ticket to overflow from the lab."""


def eligible(
    *,
    repository_is_light: bool | None,
    lab_memory_is_full: bool | None,
    plan_window_has_room: bool | None,
) -> bool:
    """Decide from caller-supplied facts. None means the condition is unknown."""
    return (
        repository_is_light is True
        and lab_memory_is_full is True
        and plan_window_has_room is True
    )
