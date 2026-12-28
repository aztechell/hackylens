"""Evaluate one physical WDT1 recovery of a selected boot script."""

from __future__ import annotations

import hashlib
import re


class IncompleteWatchdogTrace(ValueError):
    """The trace does not identify or observe the claimed recovery."""


def check(fixture: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    if [event["event"] for event in events] != [
        "watchdog_context", "watchdog_trigger", "watchdog_recovered", "watchdog_restored",
    ]:
        raise IncompleteWatchdogTrace("expected baseline, trigger, recovery, and restoration observations")
    context, trigger, recovered, restored = events
    provenance = target["watchdog"]
    board = target["board"]
    original = context["hello"]
    version = original["firmware_version"]
    source = fixture["source"].encode("ascii")
    source_hash = hashlib.sha256(source).hexdigest()
    script = context["script"]
    if (context["board"] != board or context["fixture_sha256"] != fixture_sha
            or provenance["image_sha256"] != target["image_sha256"]
            or any(context.get(key) != value for key, value in provenance.items())
            or context["source_sha256"] != source_hash or script in context["files"]):
        raise IncompleteWatchdogTrace("test source or image identity does not match the target and fixture")
    hello = trigger["diagnostic_hello"]
    if (hello["firmware_version"] != version + "-q03-watchdog"
            or trigger["modem_lines"] != {"dtr": False, "rts": False}
            or hello["boot_flags"] != 0 or trigger["initial_status"]["runtime_state"] in {1, 2, 3}):
        raise IncompleteWatchdogTrace("the trigger was not isolated to a normal diagnostic boot on a passive UART")
    for sample in (original, hello, recovered["hello"], restored["hello"]):
        if (sample["board"], sample["filesystem_state"]) != (board, 5):
            raise IncompleteWatchdogTrace("board or mounted USERFS identity changed between observations")

    original_selection = context["selection"]
    count = original_selection["pin_count"]
    intended = {"pin_count": count + 1, "boot_pin": count, "autostart_id": fixture["boot_autostart_id"]}
    if trigger["selection"] != intended:
        raise IncompleteWatchdogTrace("the injected script was not selected to boot again")
    if restored["persisted_test_selection"] != intended:
        raise ValueError("the selected test shortcut did not survive the WDT1 reset")
    if restored["restored_selection"] != original_selection:
        raise ValueError("the original pin count or boot selection was not restored")

    running = trigger["running_status"]
    mode = fixture["mode"]
    limit = fixture["run_limit_ms" if mode == "stop" else "deadline_run_limit_ms"]
    if trigger["mode"] != mode or trigger["run_limit_ms"] != limit:
        raise IncompleteWatchdogTrace("the measured trigger or run limit does not match the declared case")
    if (fixture["ready"] not in trigger["stdout"].splitlines() or running["run_id"] != trigger["run_id"]
            or running["runtime_state"] != 2 or running["source_bytes"] != len(source)
            or not running["deadline_us"] > running["heartbeat_us"] >= running["started_us"]):
        raise IncompleteWatchdogTrace("the intended script was not observed running before the trigger")
    uart = trigger["uart"]
    if hashlib.sha256(uart.encode("latin-1")).hexdigest() != trigger["uart_sha256"]:
        raise IncompleteWatchdogTrace("the UART observations do not match the recorded capture hash")
    arms = list(re.finditer(r"Q03WARM (STOP|DEADLINE) (\d+) (\d+) (\d+)\r?\n", uart))
    boot = uart.find(f"[BOOT] HackyLens {version} full")
    if len(arms) != 1 or boot < 0:
        raise IncompleteWatchdogTrace("watchdog arm and installed firmware boot were not both recorded")
    cause = arms[0][1]
    run_id, arm_delay, timeout = map(int, arms[0].groups()[1:])
    if arms[0].start() >= boot or run_id != trigger["run_id"]:
        raise ValueError("the independently armed watchdog did not precede the observed boot for this run")
    grace = fixture[f"{mode}_grace_us"]
    if cause != mode.upper() or arm_delay < grace or timeout != fixture["watchdog_timeout_ms"]:
        raise ValueError("the watchdog used an incorrect trigger, grace or timeout")
    unframed = trigger["console_unframed_us"]
    boot_elapsed = trigger["boot_elapsed_us"]
    if mode == "stop":
        if not (0 <= trigger["stop_acknowledged_us"] <= unframed < arm_delay < boot_elapsed):
            raise ValueError("STOP acknowledgment, watchdog arm and reboot timestamps are inconsistent")
        if running["deadline_us"] - running["heartbeat_us"] <= arm_delay:
            raise IncompleteWatchdogTrace("the STOP trigger cannot be distinguished from the run deadline")
    elif "stop_acknowledged_us" in trigger or not (0 <= unframed < limit * 1000 < limit * 1000 + arm_delay < boot_elapsed):
        raise ValueError("the deadline recovery did not follow the expiry of the configured run limit")
    if boot_elapsed > fixture["recovery_observation_us"]:
        raise ValueError("recovery exceeded the declared observation window")

    if recovered["hello"]["firmware_version"] != version:
        raise ValueError("the whole device did not reboot into the installed image")
    if not recovered["hello"]["boot_flags"] & fixture["reset_flag"]:
        raise ValueError("the installed image did not report the WDT1 reset cause")
    if uart.find(fixture["suppression_line"], boot) < 0:
        raise ValueError("the recovery boot did not report suppression of the selected script")
    samples = recovered["status_samples"]
    if (len(samples) < 2 or samples[-1]["elapsed_us"] < fixture["idle_observation_us"]
            or any(old["elapsed_us"] >= new["elapsed_us"] for old, new in zip(samples, samples[1:]))):
        raise IncompleteWatchdogTrace("missing the full post-reset observation window")
    if any((sample["state"], sample["run_id"], sample["exit_reason"]) != (0, 0, 0) for sample in samples):
        raise ValueError("a run started on the recovery boot")
    expected_files = {**context["files"], script: {"bytes": len(source), "startup": False, "sha256": source_hash}}
    if recovered["files"] != expected_files:
        raise ValueError("WDT1 reset changed a retained USERFS artifact")
    if (restored["files"] != context["files"] or restored["hello"]["firmware_version"] != version
            or restored["hello"]["boot_flags"] != 0):
        raise ValueError("the normal boot did not restore the original USERFS and image state")
    initial_status, final_status = context["status"], restored["status"]
    active = {1, 2, 3}
    if ((initial_status["runtime_state"] in active) != (final_status["runtime_state"] in active)
            or initial_status["runtime_state"] in active and initial_status["source_bytes"] != final_status["source_bytes"]):
        raise ValueError("the original autostart behavior did not resume")
