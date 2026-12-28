"""Score physical PWM register observations from native and interpreted Lights calls."""

from __future__ import annotations

from dataclasses import dataclass


class IncompleteLightsTrace(ValueError):
    """The target or a required PWM observation was not established."""


@dataclass(frozen=True)
class Channel:
    clock_hz: int
    low_count: int
    high_count: int
    control: int
    writes: int


def trial(events: list[dict], target: dict, fixture_sha: str) -> dict:
    if len(events) != 1 or events[0]["event"] != "lights_correspondence":
        raise IncompleteLightsTrace("expected one Lights trial")
    event = events[0]
    provenance = target["lights_correspondence"]
    hello = event["hello"]
    if (any(event[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or event["fixture_sha256"] != fixture_sha or hello["board"] != target["board"]
            or hello["firmware_version"] != provenance["firmware_version"]
            or any(event[key] != value for key, value in provenance.items() if key != "firmware_version")):
        raise IncompleteLightsTrace("Lights trial does not identify the exact firmware and script bytes")
    if event["userfs_restored"] is not True:
        raise ValueError("USERFS changed during the Lights trial")
    return event


def snapshot(line: str) -> tuple[int, tuple[Channel, ...]]:
    command, *fields = line.split()
    if command != "Q03PWMSNAP" or len(fields) != 21 or not all(field.isdecimal() for field in fields):
        raise IncompleteLightsTrace("malformed PWM register observation")
    nominal_hz, *registers = map(int, fields)
    channels = tuple(Channel(*registers[start:start + 5]) for start in range(0, len(registers), 5))
    return nominal_hz, channels


def outputs(line: str) -> tuple:
    nominal_hz, channels = snapshot(line)
    return nominal_hz, tuple((ch.clock_hz, ch.low_count, ch.high_count, ch.control) for ch in channels)


def expected_levels(row: dict) -> tuple[int, ...]:
    rgb_percent = [((component * 1000 + 127) // 255 + 5) // 10 for component in row["rgb"]]
    return row["illumination"], *rgb_percent


def check_pwm(line: str, levels: tuple[int, ...], active_low: bool, phase: str) -> None:
    nominal_hz, channels = snapshot(line)
    if not nominal_hz:
        raise IncompleteLightsTrace(f"{phase}: nominal PWM frequency unavailable")
    for name, channel, level in zip(("illumination", "red", "green", "blue"), channels, levels, strict=True):
        period = channel.clock_hz // nominal_hz
        high_duty = 100 - level if active_low else level
        enabled = active_low or level != 0
        # The K210 SDK gives an enabled zero-length PWM interval one clock tick.
        high_min = max(1 if enabled else 0, (period * high_duty) // 100 - 1)
        high_max = max(1 if enabled else 0, (period * high_duty + 99) // 100)
        low_min = max(1 if enabled else 0, (period * (100 - high_duty)) // 100)
        low_max = max(1 if enabled else 0, (period * (100 - high_duty) + 99) // 100 + 1)
        control = 0x0F if enabled else 0x04
        if (period <= 0 or (channel.control & 0x0F) != control or not high_min <= channel.high_count <= high_max
                or not low_min <= channel.low_count <= low_max
                or channel.low_count + channel.high_count not in (period, period + 1)):
            raise ValueError(f"{phase}: {name} PWM {channel} differs from the expected {level}% light level")


def require_complete(run: dict, name: str) -> list[str]:
    terminal = run["terminal"]
    if (terminal["run_id"] != run["run_id"] or terminal["runtime_state"] != 4 or terminal["exit_reason"] != 1):
        raise ValueError(f"{name} script did not complete normally")
    return run["output"]


def check_levels(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    active_low = case["active_low"][target["board"]]
    native, script = event["native"], event["script"]
    stdout = require_complete(script, "Lights levels")
    previous_native = previous_script = event["baseline"]
    for index, row in enumerate(case["levels"]):
        phase = row["phase"]
        invalid = row["illumination"] > 100 or any(component > 255 for component in row["rgb"])
        result = -1 if invalid else 0
        if native[phase]["status"] != f"Q03LIGHTRESULT {index} {result} {result}":
            raise ValueError(f"native {phase}: wrong Lights result")
        outcome = "invalid" if invalid else "success"
        for channel in ("illumination", "rgb"):
            if f"Q03LIGHT {phase} {channel} {outcome}" not in stdout:
                raise ValueError(f"script {phase}: wrong Lights result for {channel}")
        native_pwm, script_pwm = native[phase]["pwm"], script[phase]
        if invalid:
            if native_pwm != previous_native or script_pwm != previous_script:
                raise ValueError("invalid Lights arguments changed the hardware or issued a PWM write")
        else:
            levels = expected_levels(row)
            check_pwm(native_pwm, levels, active_low, f"native {phase}")
            check_pwm(script_pwm, levels, active_low, f"script {phase}")
            if outputs(native_pwm) != outputs(script_pwm):
                raise ValueError(f"{phase}: native and interpreted calls configured different PWM states")
            for current, previous in ((native_pwm, previous_native), (script_pwm, previous_script)):
                if not all(new.writes > old.writes for new, old in zip(snapshot(current)[1], snapshot(previous)[1])):
                    raise ValueError(f"{phase}: a claimed Lights channel did not reach the physical PWM driver")
        previous_native, previous_script = native_pwm, script_pwm


def check_authority(case: dict, events: list[dict], target: dict, fixture_sha: str) -> None:
    event = trial(events, target, fixture_sha)
    native, script = event["native"], event["script"]
    conflict, reverse = event["script_conflict"], event["native_conflict"]
    stdout = require_complete(conflict, "competing Lights")
    if any(f"Q03LIGHT conflict {channel} binding busy" not in stdout for channel in ("illumination", "rgb")):
        raise ValueError("MicroPython did not reject both claims with BUSY while native held Lights")
    if conflict["pwm"] != native["held"]["pwm"]:
        raise ValueError("a competing MicroPython call changed the native owner's PWM state")
    if reverse["status"] != f"Q03LIGHTRESULT {len(case['levels'])} -6 -6":
        raise ValueError("native SDK did not reject both claims with BUSY while MicroPython held Lights")
    if reverse["pwm"] != script["middle"]:
        raise ValueError("the competing native claim changed the script owner's PWM state")
    baseline = outputs(event["baseline"])
    for phase in ("native_released", "script_released", "retry_released"):
        if outputs(event[phase]) != baseline:
            raise ValueError(f"{phase}: scoped release did not restore the original Lights settings")
    retry = event["native_retry"]
    if retry["status"] != "Q03LIGHTRESULT 0 0 0" or outputs(retry["pwm"]) != outputs(native["middle"]["pwm"]):
        raise ValueError("native Lights could not reacquire and restore the expected PWM settings after script release")
