"""Check focused v0.2 observations without depending on private runtime state."""

from collections import Counter


def require(condition, message):
    if not condition:
        raise ValueError(message)


def retirement(events, *, fault):
    def named(name):
        return [event for event in events if event["event"] == name]

    stops, cleanups, closes = named("stop"), named("cleanup"), named("closed")
    require(len(stops) == len(cleanups) == len(closes) == 1,
            "Expected one stop, one integration cleanup and one close result")
    stop, cleanup, closed = stops[0], cleanups[0], closes[0]
    require(closed["outcome"] == ("io" if fault else "success"), "Close did not retain the first failure")
    require(cleanup["deadline_us"] == stop["deadline_us"], "Cleanup lost the original deadline")
    claims = named("scope_claim")
    held = [claim["capability"] for claim in claims if claim["phase"] == "start" and claim["granted"]]
    require(Counter(held) == Counter(("light-base", "display-base", "link")), "Expected three scoped claims")
    attempted = named("provider_retire")
    require(Counter(item["capability"] for item in attempted) == Counter(held),
            "Retirement did not attempt each held resource exactly once")
    require(all(stop["deadline_us"] == item["deadline_us"] and not item["held_after"] for item in attempted),
            "A provider lost the original deadline or retained client authority")
    require(all(events.index(stop) < events.index(item) < events.index(cleanup) < events.index(closed)
                for item in attempted), "Stop, provider retirement and integration cleanup are out of order")
    require(all(item["outcome"] == ("deadline" if fault and item["capability"] == "light-base" else "success")
                for item in attempted), "Expected the selected provider fault and the successful peers")

    denied = {(claim["phase"], claim["capability"]) for claim in claims if not claim["granted"]}
    require({(phase, capability) for phase in ("notification", "stop")
             for capability in ("light-rgb", "display-overlay", "service-work")} <= denied,
            "Teardown admitted new scoped work or its probe was missing")
    reuse = {claim["capability"]: claim["granted"] for claim in claims if claim["phase"] == "reuse"}
    require(reuse == {"light-base": not fault, "light-rgb": True, "display-base": True, "link": True},
            "Unsafe reuse was admitted or a local failure poisoned unrelated resources")

    finished = named("scope_retired")
    require(len(finished) == 1 and finished[0]["context"] == "stale", "The expired context survived teardown")
    deliveries = named("delivery")
    stages = Counter((item["phase"], item["capability"]) for item in deliveries)
    expected = Counter((phase, "") for phase in
                       ("before_close", "notification", "stop", "cleanup", "closed", "reopened_old", "reopened_current"))
    expected.update(("provider", capability) for capability in held)
    require(stages == expected, "Completion observations are missing or duplicated")
    for item in deliveries:
        if item["phase"] in {"before_close", "reopened_current"}:
            require(item["outcome"] == "success" and item["callbacks"] == 1 and item["state_changed"],
                    "A valid completion failed its positive control")
        else:
            require(item["outcome"] == "stale" and item["callbacks"] == 0 and not item["state_changed"],
                    f"An old completion was accepted or had effects during {item['phase']}")


def completed_stop_repeat(effects):
    """Score the completed-cleanup case, including an old result and a fresh session."""
    required = ("repeat_jobs", "repeat_releases", "repeat_effects", "old_result_after_repeat",
                "old_result_after_reopen", "fresh_result_after_reopen")
    if any(effects.get(field) is None for field in required):
        return "NOT RUN"
    safe = (not effects["repeat_jobs"] and not effects["repeat_releases"] and not effects["repeat_effects"]
            and not effects["old_result_after_repeat"] and not effects["old_result_after_reopen"]
            and effects["fresh_result_after_reopen"])
    return "PASS" if safe else "FAIL"


def launcher_pins(*, promised, stored, reachable):
    """Score launcher reachability; the result applies to the optional feature."""
    if promised is False:
        return "NOT APPLICABLE"
    if promised is not True or stored is None or reachable is None:
        return "NOT RUN"
    require(0 <= reachable <= stored, "Reachable pins must be a subset of stored pins")
    return "PASS" if reachable == stored else "FAIL"


def conflicting_operation(*, rule, outcome, changed, partial_claim=False, held_frame_preserved=None, rejection="busy"):
    """Score an observed operation only against an established policy for it."""
    if rule is None or outcome is None:
        return "NOT RUN"
    if rule == "conflict":
        if outcome == "success" or changed or partial_claim:
            return "FAIL"
        if changed is None or partial_claim is None or rejection is None:
            return "NOT RUN"
        return "PASS" if outcome == rejection else "FAIL"
    if rule == "compatible":
        if held_frame_preserved is None:
            return "NOT RUN"
        return "PASS" if outcome == "success" and held_frame_preserved else "FAIL"
    raise ValueError(f"Unexpected operation rule {rule}")
