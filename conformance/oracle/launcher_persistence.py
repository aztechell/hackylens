"""Compare actual persisted launcher entries, menu contents and app exits."""

from __future__ import annotations


def check(fixture: dict, events: list[dict], target: dict) -> None:
    """Each file that fits remains visible after reload, and a full set rejects one more."""
    launcher = target["launcher"]
    builtin_ids = launcher["builtin_ids"]
    capacity = launcher["pin_capacity"]
    presentation = launcher["presentation_capacity"]
    context = {
        "event": "launcher_context", "board": target["board"], "image_sha256": target["image_sha256"],
        "diagnostic_sha256": launcher["diagnostic_sha256"],
    }
    if not events or any(events[0].get(key) != value for key, value in context.items()):
        raise IncompleteLauncherTrace("launcher trace does not identify the target and diagnostic images")
    events = events[1:]
    inventories = [event for event in events if event["event"] == "launcher_inventory"]
    if [event["phase"] for event in inventories] != fixture["phases"]:
        raise IncompleteLauncherTrace("initial, full, reloaded and cleaned inventories are required")
    if any(event["event"] not in {"launcher_inventory", "launcher_pin", "launcher_reload", "launcher_run"}
           for event in events):
        raise IncompleteLauncherTrace("unexpected launcher event")

    initial, full, reloaded, cleaned = inventories
    initial_pins = names(initial["stored"])
    attempts = [event for event in events if event["event"] == "launcher_pin"]
    new_names = names([event["name"] for event in attempts])
    if (len(initial_pins) > capacity or new_names & initial_pins
            or len(attempts) != capacity - len(initial_pins) + 1):
        raise IncompleteLauncherTrace("the test needs fresh attempts through one beyond pin capacity")
    expected_results = [fixture["expect"]["accepted"]] * (len(attempts) - 1)
    expected_results.append(fixture["expect"]["rejected"])
    if [event["result"] for event in attempts] != expected_results:
        raise ValueError("at least one pin was admitted or rejected incorrectly at the capacity boundary")

    moves = [event for event in events if event["event"] == "launcher_reload"]
    if len(moves) != 1:
        raise IncompleteLauncherTrace("one persistence reload between inventories is required")
    if not (events.index(full) < events.index(moves[0]) < events.index(reloaded)):
        raise IncompleteLauncherTrace("persistence reload did not occur between observations")
    if moves[0]["unmount"] != 0 or moves[0]["mount"] != 0:
        raise ValueError("the filesystem did not reload its saved pins")
    if any(not (events.index(initial) < events.index(attempt) < events.index(full))
           for attempt in attempts):
        raise IncompleteLauncherTrace("pin attempts must precede the capacity inventory")

    admitted = names([event["name"] for event in attempts[:-1]])
    for event, expected in ((initial, initial_pins), (full, initial_pins | admitted),
                            (reloaded, initial_pins | admitted), (cleaned, initial_pins)):
        stored = names(event["stored"])
        visible = names(event["visible"])
        if event["pin_capacity"] != capacity or event["presentation_capacity"] != presentation:
            raise ValueError(f"{event['phase']}: observed capacities differ from the declaration")
        if names(event["native"]) != set(builtin_ids):
            raise ValueError(f"{event['phase']}: built-in menu identities changed")
        if stored != expected or visible != stored or event["total"] != len(builtin_ids) + len(stored):
            raise ValueError(f"{event['phase']}: the menu did not preserve every persisted entry")
        if event["total"] > presentation:
            raise ValueError(f"{event['phase']}: menu exceeds the declared presentation capacity")

    runs = [event for event in events if event["event"] == "launcher_run"]
    if names([event["name"] for event in runs]) != admitted:
        raise IncompleteLauncherTrace("every newly accepted entry must be launched after reload")
    if not admitted:
        raise IncompleteLauncherTrace("at least one test pin must be admitted and launched")
    for run in runs:
        if not (events.index(reloaded) < events.index(run) < events.index(cleaned)):
            raise IncompleteLauncherTrace("test shortcuts must launch after reload and before cleanup")
        marker = fixture["launch_marker_prefix"] + run["name"]
        if (run["opened"] != 1 or run["exit_reason"] != fixture["expect"]["exit_reason"]
                or marker not in run["stdout"].splitlines()):
            raise ValueError(f"{run['name']}: the saved launcher entry did not run its program")


class IncompleteLauncherTrace(ValueError):
    """The observations cannot evaluate the launcher boundary."""


def names(items: list[str]) -> set[str]:
    if (not isinstance(items, list) or any(not isinstance(item, str) or not item for item in items)
            or len(set(items)) != len(items)):
        raise IncompleteLauncherTrace("launcher identities must be nonempty, unique strings")
    return set(items)
