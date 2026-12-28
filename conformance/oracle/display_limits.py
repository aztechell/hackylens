"""Score Display pressure using staged pool counters and completed panel writes."""

from __future__ import annotations

from conformance.oracle.display_correspondence import (
    IncompleteDisplayTrace, check_frame, expected_frame,
)


def check(case: dict, events: list[dict], target: dict, fixture_sha: str, panel_fixture: dict,
          panel_sha: str) -> None:
    if len(events) != 1 or events[0]["event"] != "display_limits":
        raise IncompleteDisplayTrace("expected one Display resource pressure trial")
    event = events[0]
    provenance = target["display_limits"]
    hello, native, script = (event[key] for key in ("hello", "native", "script"))
    board = target["board"]
    if (any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")
            or hello["board"] != board or hello["firmware_version"] != provenance["firmware_version"]
            or event["fixture_sha256"] != fixture_sha or event["panel_fixture_sha256"] != panel_sha
            or script["source_sha256"] != event["script_sha256"]):
        raise IncompleteDisplayTrace("Display pressure trial does not identify its target, fixtures and script")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the Display pressure trial")

    width, height = panel_fixture["dimensions"][board]
    base = expected_frame(panel_fixture, board, base=True)
    last_rect = {"rect": case["last_rect"][:4], "color": case["last_rect"][4], "filled": True}
    commands, text_bytes = case["commands"], case["text_bytes"]
    frames = {}
    for name, mode, capacity, background in (("commands", 3, commands, case["background"]),
                                             ("text", 4, text_bytes, case["text_background"])):
        frames[name] = expected_frame({**panel_fixture, "background": background, "shapes": [last_rect]},
                                      board, base=False)
        log = native[name]["log"]
        if (f"Q03DSPLIMITDRAW {mode} {commands} {text_bytes} {capacity} -14 0" not in log
                or f"Q03DSPDRAW {mode} {width} {height} 0" not in log):
            raise ValueError(f"native {name}: failed to admit the declared capacity and reject one more")
        check_frame(native[name]["frame"], frames[name], f"native {name} after rejection")

    for failure in ("batch-overflow", "single-overflow", "text-overflow"):
        if f"Q03DSP {failure} ValueError" not in script["output"]:
            raise ValueError(f"MicroPython {failure}: expected ValueError")
    terminal = script["terminal"]
    if (terminal["run_id"], terminal["runtime_state"], terminal["exit_reason"], terminal["output_dropped"]) != (
            script["run_id"], 4, 1, 0):
        raise ValueError("MicroPython Display pressure run did not complete cleanly")

    usage = {"commands-ready": (commands - 1, 0), "commands-rejected": (commands - 1, 0),
             "commands-full": (commands, 0),
             "text-ready": (1 + 2 * (text_bytes // case["text_chunk"]), text_bytes),
             "text-rejected": (1 + 2 * (text_bytes // case["text_chunk"]), text_bytes)}
    for phase, (count, size) in usage.items():
        if script[phase]["usage"] != f"Q03DSPUSAGE {count} {size}":
            raise ValueError(f"MicroPython {phase}: incorrect staged usage or partial retention after overflow")

    before = check_frame(native["base"]["frame"], base, "native base before script")
    ready, rejected, full = (check_frame(script[phase]["frame"], base, phase)
                            for phase in ("commands-ready", "commands-rejected", "commands-full"))
    commands_tx, text_ready, text_rejected = (check_frame(script[phase]["frame"], frames["commands"], phase)
                                             for phase in ("commands-presented", "text-ready", "text-rejected"))
    text_tx = check_frame(script["text-presented"]["frame"], frames["text"], "text-presented")
    retired = check_frame(script["retired"], base, "native base after script exits")
    if not before <= ready == rejected == full < commands_tx == text_ready == text_rejected < text_tx < retired:
        raise ValueError("Display transfer generation changed during staging or failed to advance at presentation")
