"""Compare lifecycle observations with the state and ordering contract."""

from __future__ import annotations

from conformance.oracle.time import require, uint


class TimestampRegression(ValueError):
    """An accepted application event regressed in the same instance."""


class FirstErrorLost(ValueError):
    """The stored instance error differs from the primary terminal error."""


class NewScopeDuringTeardown(ValueError):
    """A terminal callback acquired authority it did not already hold."""


def check(case: dict, events: list[dict], limits: dict) -> None:
    app = None
    instance = None
    prior_instances = set()
    sequence = 0
    timestamp = 0
    deadline = None
    observations = []
    timer_delays = []
    acquired = set()
    created_deadline = None
    wakeup_values = []
    back_sequences = []
    close_reasons = []
    wakeup_fixture = "wakeup_values" in case
    for event in events:
        kind = event["event"]
        fields = [kind]
        if kind in {"prepare", "start", "back", "media", "runtime_close", "wakeup", "timer", "render", "stop"}:
            fields.append(event["app"])
        if kind in {"prepare", "request_close", "retire", "saved_context", "present", "callback_exit",
                    "abort_render", "surface_after_render"}:
            fields.append(event["outcome"])
        if kind == "app_close_request":
            fields.extend((event["phase"], event["outcome"]))
        if kind == "input_result":
            require(event["consumed"] in (0, 1), "invalid input consumption flag")
            fields.append(str(event["consumed"]))
        if kind == "nested_dispatch":
            fields.extend((event["action"], event["outcome"]))
        if kind == "scope_claim":
            phase, capability, status = (event[name] for name in ("phase", "capability", "outcome"))
            fields.extend((phase, capability, status))
            require(event["granted"] is (status == "success"), "claim status and returned authority disagree")
            if event["granted"] and phase == "start":
                acquired.add(capability)
            if event["granted"] and phase in {"notification", "stop"} and capability not in acquired:
                raise NewScopeDuringTeardown(f"{phase} granted new {capability} authority")
        if kind == "teardown_clock":
            fields.append(event["outcome"])
            require(created_deadline is None, "teardown computed more than one deadline")
            budget, now, created_deadline = (event[name] for name in ("budget_us", "now_us", "deadline_us"))
            require(uint(now) and uint(budget) and budget > 0 and budget == limits["teardown_budget_us"],
                    "teardown did not use its declared positive budget")
            wanted = now + budget if event["outcome"] == "success" else 0
            require(uint(created_deadline) and created_deadline < 2**64 - 1 and created_deadline == wanted,
                    "teardown clock did not produce its expected absolute or expired deadline")
        if kind == "provider_retire":
            fields.extend((event["capability"], event["outcome"]))
            expected_deadline = deadline if deadline is not None else created_deadline
            require(expected_deadline is not None and expected_deadline == event["deadline_us"],
                    "provider retirement changed the computed teardown deadline")
            require(event["held_after"] is False, "provider retained authority after forced retirement")
            if case.get("expired_at_retire"):
                require(event["now_us"] >= expected_deadline, "provider retirement was not observed after expiry")
        if kind == "scope_retired":
            fields.append(event["context"])
            require(event["state_nonzero_bytes"] == 0, "retired state was not cleared")
        if kind == "saved_context":
            require(event["borrowed"] is False, "a copied context exposed active instance storage")
        if kind == "start":
            instance = event["instance"]
            require(uint(instance) and instance > 0 and instance not in prior_instances,
                    "start reused or failed to establish an instance identity")
            require(event["state_nonzero_bytes"] == 0, "declared state was not cleared before start")
            prior_instances.add(instance)
            app = event["app"]
            sequence = 0
            timestamp = 0
        if kind in {"back", "media", "runtime_close", "wakeup", "timer", "render", "stop"}:
            require(event["app"] == app and event["instance"] == instance,
                    "callback belongs to a different instance")
        if kind in {"back", "media", "runtime_close", "wakeup", "timer"}:
            require(uint(event["sequence"]) and sequence < event["sequence"] < 2**64,
                    "accepted event sequence did not increase")
            event_time = event["timestamp_us"]
            require(uint(event_time), "invalid monotonic timestamp")
            if case.get("check_timestamps") and event_time < timestamp:
                raise TimestampRegression(
                    f"{kind} timestamp {event_time} preceded prior event {timestamp} in instance {instance}"
                )
            sequence, timestamp = event["sequence"], event_time
        if kind == "back":
            back_sequences.append(event["input_sequence"])
        if kind == "runtime_close" and "close_reasons" in case:
            close_reasons.append(event["reason"])
        if kind == "wakeup" and wakeup_fixture:
            wakeup_values.append(event["value"])
        if kind == "timer":
            require(uint(event["scheduled_us"]) and event["scheduled_us"] <= event["observed_us"]
                    and event["observed_us"] == timestamp,
                    "timer scheduled and observed fields disagree with the supplied time domain")
            timer_delays.append(event["observed_us"] - event["scheduled_us"])
        if kind == "stop":
            deadline = event["deadline_us"]
            if created_deadline is not None:
                require(deadline == created_deadline, "stop did not receive the computed deadline")
            if case.get("expired_at_stop"):
                require(uint(deadline) and deadline <= event["now_us"],
                        "clock failure did not pass an expired deadline to stop")
            else:
                require(uint(deadline) and deadline < 2**64 - 1 and deadline > event["now_us"],
                        "stop did not receive a finite future deadline in the nominal-clock fixture")
        if kind == "retire":
            expected_deadline = deadline if deadline is not None else created_deadline
            if expected_deadline is not None:
                require(event["deadline_us"] == expected_deadline, "retirement did not receive the computed deadline")
                if case.get("expired_at_retire"):
                    require(event["now_us"] >= expected_deadline, "retirement was not observed after expiry")
            deadline = None
        if kind == "return":
            if wakeup_fixture and "wakeup" in event["action"] and event["outcome"] == "stale":
                require(event["dispatch_sequence"] == sequence, "a rejected completion changed event sequencing")
            failure = case.get("retained_failure")
            if failure and event["outcome"] == failure and event["first_error"] != failure:
                raise FirstErrorLost(f"{event['action']} returned {failure}, but the instance retained "
                                     f"{event['first_error']}")
            fields.extend(event[name] for name in ("action", "outcome", "active_app", "first_error"))
        observations.append(" ".join(fields))

    expected = case["observations"]
    for index, (actual, wanted) in enumerate(zip(observations, expected), start=1):
        require(actual == wanted, f"observation {index}: expected {wanted!r}, observed {actual!r}")
    require(len(observations) == len(expected),
            f"expected {len(expected)} observations, received {len(observations)}")
    require(timer_delays == case.get("timer_delays_us", []),
            f"observed timer delays {timer_delays}, expected {case.get('timer_delays_us', [])}")
    if wakeup_fixture:
        require(wakeup_values == case["wakeup_values"], "wakeup callback values differ from the issued operations")
    if "back_sequences" in case:
        require(back_sequences == case["back_sequences"], "Back callbacks changed the provider sequence or retention order")
    if "close_reasons" in case:
        require(close_reasons == case["close_reasons"], "runtime-close reported a different termination cause")
