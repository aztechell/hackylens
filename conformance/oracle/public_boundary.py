"""Check physical build records for the public K210 migration boundary."""

from __future__ import annotations

import re


class IncompleteBoundaryTrace(ValueError):
    """A route, build or control is unaccounted for."""


HARDWARE = ("hal_", "hk_board_", "dmac_", "dvp_", "fpioa_", "gpio_", "gpiohs_", "i2c_", "kpu_",
            "plic_", "pwm_", "sd_spi_", "spi_", "sysctl_", "timer_", "uart_", "uarths_", "wdt_")


def check(case: dict, events: list[dict], manifest: dict, fixtures: dict) -> None:
    if len(events) != 1 or events[0]["event"] != "service_boundary":
        raise IncompleteBoundaryTrace("one full/native-only comparison is required")
    record, target = events[0], manifest["target"]
    dual, replay = target["dual_execution"], target["sky_glide"]
    if (record["revision"] != manifest["implementation_revision"]
            or record["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or any(record[k] != v for k, v in fixtures.items())
            or record["full"]["image_sha256"] != target["image_sha256"]
            or record["full"]["elf_sha256"] != dual["elf_sha256"]
            or record["native"]["image_sha256"] != dual["native_only_sha256"]
            or record["native"]["image_sha256"] == record["full"]["image_sha256"]
            or set(record["full"]["apps"]) != set(dual["native_registry_ids"])
            or record["prototype"]["source_sha256"] != replay["prototype_sha256"]):
        raise IncompleteBoundaryTrace("the inspected profiles do not match the paired workload and target")
    script = record["prototype"]
    if (script["imports"] != case["prototype_imports"]
            or not set(case["prototype_operations"]) <= set(script["calls"])):
        raise ValueError("prototype imports or public service selection changed")
    full = record["full"]
    if set(full["providers"]) != set(record["native"]["providers"]) or not set(case["providers"]) <= set(full["providers"]):
        raise IncompleteBoundaryTrace("the two builds must declare the same providers including Display and Time")
    for profile in ("full", "native"):
        data = record[profile]
        routes = data["routes"]
        if data["board"] != target["board"] or case["workload"] not in data["apps"]:
            raise IncompleteBoundaryTrace("the paired application is absent from the inspected board")
        if data["dependency_errors"] or data["symbol_errors"]:
            raise ValueError(f"{profile}: forbidden header or linked object dependency")
        linked = set(case["elf_symbols"])
        if profile == "full":
            linked.update(case["script_symbols"])
        if set(data["linked"]) != linked or ("micropython" in data["apps"]) != (profile == "full"):
            raise ValueError(f"{profile}: unexpected linked native or interpreted execution route")
        for path, route in routes.items():
            if any(not re.fullmatch(r"[0-9a-f]{64}", route[k]) for k in ("source_sha256", "object_sha256")):
                raise IncompleteBoundaryTrace(f"{path}: missing source or object fingerprint")
        for path in (case["native_core"], case["native_app"]):
            route = routes[path]
            if (route["source_sha256"] != replay["native_sources"][path]
                    or not route["headers"]):
                raise IncompleteBoundaryTrace(f"{path}: source or include record differs from the replay")
            if any(not h.startswith(("firmware/src/apps/sky_glide/", "firmware/include/hackylens/capability/"))
                   for h in route["headers"]) or any(not h.startswith("hackylens/app/") for h in route["sdk_headers"]):
                raise ValueError(f"{path}: private implementation header in the portable application")
        app = routes[case["native_app"]]
        if ("hackylens/app/runtime.h" not in app["sdk_headers"] or routes[case["native_core"]]["imports"]
                or not set(case["native_calls"]) <= set(app["imports"])
                or any(not name.startswith(("hk_app_", "hk_input_", "hk_display_", "hk_time_", "sky_game_"))
                       for name in app["imports"])):
            raise ValueError(f"{profile}: the game depends on services outside the public boundary")
        for path in data["providers"]:
            provider = routes[path]
            if (not provider["headers"] or not re.fullmatch(r"[0-9a-f]{64}", provider["stripped_sha256"])):
                raise IncompleteBoundaryTrace(f"{path}: provider missing from comparison")
            if any(name.startswith(("hk_app_", "sky_", "mp_", "micropython_", "binding_"))
                   for name in provider["imports"]) or any(
                       "/apps/" in h or "/adapters/micropython/" in h for h in provider["headers"]):
                raise ValueError(f"{path}: provider depends on an app or language binding")
            if any(provider[key] != full["routes"][path][key] for key in ("source_sha256", "stripped_sha256")):
                raise ValueError(f"{path}: provider changed with interpreter selection")
    binding, bridge = (full["routes"][case[k]] for k in ("binding", "bridge"))
    if (not {"micropython_binding_call", "hk_time_now_us"} <= set(binding["imports"])
            or not set(case["bridge_calls"]) <= set(bridge["imports"])):
        raise ValueError("the language binding does not reach the required typed service operations")
    for route in (binding, bridge):
        if any(s.startswith(HARDWARE) for s in route["imports"]) or any(
                h.startswith(("platforms/", "boards/", "firmware/src/drivers/")) for h in route["headers"]):
            raise ValueError("a language adapter directly depends on the board or its hardware")
