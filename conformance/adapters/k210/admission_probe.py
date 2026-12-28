"""Build a RAM-only admission/stop fault fixture from the identified release."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210 import micropython_dispatch_probe as dispatch
from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json

HERE = Path(__file__).parent
FIXTURE = ROOT / "conformance/fixtures/admission_stop.json"
IMAGE = "admission-stop.bin"
SUFFIX = "-q13"
BUTTONS = "firmware/src/apps/buttons/buttons_app.c"
INTEGRATION = "firmware/src/runtime/app_runtime_integration.c"
RUNTIME = "firmware/src/services/micropython_runtime.c"
EXECUTOR = "firmware/src/services/core1_executor.c"
SOURCES = (dispatch.BRIDGE, dispatch.DEBUG, BUTTONS, INTEGRATION, RUNTIME, EXECUTOR)
INPUTS = ("admission_probe.py", "admission_probe.c", "admission_worker.c",
          "micropython_dispatch_probe.py", "micropython_dispatch_probe.c", "diagnostic.py")


def instrument(stage: Path) -> None:
    # The original LED gate delays delivery. The production dispatcher still
    # decides whether to accept, cancel or complete the request.
    dispatch.instrument(stage)
    bridge = stage / dispatch.BRIDGE
    marker = "void micropython_capability_bridge_prepare(uint32_t run_id)"
    patch_text(bridge, marker, """static unsigned q13_prepares, q13_cleanups, q13_overlay;
static int q13_retired;
void q13_bridge_report(void)
{
    const micropython_binding_control_t *c = micropython_binding_transport_control();
    printf("Q13 B %u %u %u %u %u %d %u %u %u %u\\r\\n", q13_prepares, q13_cleanups,
           q13_overlay, (unsigned)g_display_owned, (unsigned)c->run_active, q13_retired,
           c->run_id, c->request_ticket, c->complete_ticket, c->cancel_ack_ticket);
}
""" + marker)
    marker = "    control->run_active = 1U;"
    patch_text(bridge, marker, marker + "\n    ++q13_prepares;\n    q13_overlay += !!g_display_owned;")
    marker = "    binding_display_stage_reset(0U);\n    return first;"
    patch_text(bridge, marker, "    ++q13_cleanups;\n    q13_retired = (int)first;\n" + marker)
    marker = "static void micropython_worker(void *context)"
    patch_text(stage / RUNTIME, marker, (HERE / "admission_worker.c").read_text() + "\n" + marker)
    marker = "        shared->state = MICROPYTHON_RUNTIME_STOPPED;\n    __sync_synchronize();\n}"
    patch_text(stage / RUNTIME, marker, marker[:-1] + "    q13_wait_for_release();\n}")
    marker = "uint32_t core1_executor_submit(core1_executor_job_fn job, void *context)\n{"
    patch_text(stage / EXECUTOR, marker, "unsigned q13_submit_failure;\n" + marker +
               "\n    if(q13_submit_failure) { q13_submit_failure = 0U; return 0U; }")
    patch_text(stage / INTEGRATION, "static hk_result_t prepare(void *user, const hk_app_t *app)",
               "extern unsigned q13_n_prepare, q13_n_cleanup;\n"
               "extern int q13_n_prepare_result, q13_n_cleanup_result, q13_open_result, q13_close_result;\n"
               "static hk_result_t prepare(void *user, const hk_app_t *app)")
    for variable, call in (("q13_open_result", "hk_app_switch_open(&s_integration.switcher, app, input)"),
                           ("q13_close_result", "hk_app_switch_close(&s_integration.switcher, reason)")):
        patch_text(stage / INTEGRATION, f"    return {call};",
                   f"    {variable} = {call};\n    return {variable};")
    marker = "        result = hk_ui_display_bind(integration->display);"
    patch_text(stage / INTEGRATION, marker, marker + "\n    ++q13_n_prepare;\n    q13_n_prepare_result = result;")
    marker = "    integration->locked_surface = (hk_display_surface_t){0};\n    return result;"
    patch_text(stage / INTEGRATION, marker, "    ++q13_n_cleanup;\n    q13_n_cleanup_result = result;\n" + marker)
    marker = "static hk_result_t buttons_start(const hk_app_context_t *ctx)"
    patch_text(stage / BUTTONS, marker, """#include "../../runtime/app_runtime_integration.h"
#include "../../core/hk_app_registry.h"
extern unsigned q13_n_start, q13_n_stop, q13_n_fail, q13_n_generation, q13_wakes;
extern int q13_n_render, q13_n_token, q13_n_nested;
extern uint64_t q13_n_limit;
extern hk_app_wakeup_token_t q13_saved;
""" + marker)
    marker = "    state->view.pulse_buttons = input_info.pulse_buttons;"
    patch_text(stage / BUTTONS, marker, marker + """
    ++q13_n_start;
    q13_n_generation = generation;
    if(q13_n_fail == 1U)
        return HK_ERR_IO;""")
    marker = "    if(!event)\n        return HK_ERR_INVALID_ARGUMENT;"
    patch_text(stage / BUTTONS, marker, marker + """
    if(event->kind == HK_APP_EVENT_WAKEUP)
        ++q13_wakes;
    if(event->kind == HK_APP_EVENT_MEDIA)
    {
        if(q13_n_fail == 2U)
            return HK_ERR_IO;
        return hk_app_context_wakeup_token(ctx, 133U, &q13_saved);
    }""")
    marker = "    return hk_app_context_teardown_deadline(ctx, &deadline);"
    patch_text(stage / BUTTONS, marker, """    hk_app_wakeup_token_t token;
    hk_result_t result = hk_app_context_teardown_deadline(ctx, &deadline);
    ++q13_n_stop;
    q13_n_limit = result == HK_OK ? deadline.at_us : 0U;
    q13_n_render = hk_app_context_request_render(ctx, NULL);
    q13_n_token = hk_app_context_wakeup_token(ctx, 137U, &token);
    q13_n_nested = app_runtime_integration_open(hk_app_for_id("buttons"), NULL);
    return q13_n_fail == 2U ? HK_ERR_BUSY : result;""")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    probe = (HERE / "admission_probe.c").read_text().replace("Q13_TEST_SCRIPT", json.dumps(dispatch.SOURCE.decode()))
    patch_text(stage / dispatch.DEBUG, marker, probe + "\n" + marker +
               "\n    if(q13_command(cmd))\n        return;")


def build(records: Path) -> None:
    identity = read_json(records / "image.json")
    # This must also work after a clean tree rebuild. Pin the ELF from the
    # original target records instead of trusting the last local link.
    release = read_json(records.parent.parent / identity["board"] / "registry-elf.json")["elf_sha256"]
    evidence = build_diagnostic(records, IMAGE, SOURCES, instrument, SUFFIX)
    if release != evidence["release_elf_sha256"]:
        raise ValueError("release ELF changed at the preflight rebuild")
    evidence.update(inputs={i: digest(HERE / i) for i in INPUTS}, staged_sources=list(SOURCES),
                    firmware_source_diff_sha256=identity["firmware_source_diff_sha256"])
    write_json(records / "admission-build.json", evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    build(parser.parse_args().records)
