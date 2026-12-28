"""Build the K210 finite-resource pressure diagnostic in an existing release stage."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json

HERE = Path(__file__).parent
FIXTURE = ROOT / "conformance/fixtures/resource_budgets.json"
IMAGE = "resource-budgets.bin"
SUFFIX = "-q9"
BUTTONS = "firmware/src/apps/buttons/buttons_app.c"
RUNTIME = "firmware/src/services/micropython_runtime.c"
BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
SOURCES = (BRIDGE, DEBUG, BUTTONS, RUNTIME)
INPUTS = ("resource_probe.py", "resource_probe.c", "resource_arena.c", "resource_rpc.c", "diagnostic.py")


def instrument(stage: Path):
    marker = "void micropython_capability_bridge_prepare(uint32_t run_id)"
    patch_text(stage / BRIDGE, marker, (HERE/"resource_rpc.c").read_text() + "\n" + marker)
    marker = "    if(!control->run_active)\n        return;"
    patch_text(stage / BRIDGE, marker, marker + """
    if(q9_rpc()->armed && control->request_ticket != control->cancel_ticket)
        return;""")
    marker = "    control->request_ticket = ticket;"
    patch_text(stage / BRIDGE, marker, marker + "\n    q9_compete(control, ticket);")
    marker = "static uint8_t micropython_exec_source(micropython_shared_t *shared)"
    patch_text(stage / RUNTIME, marker, """#include <string.h>
extern void q9_worker_begin(unsigned, unsigned, unsigned);
extern void q9_worker_fill(void);
""" + marker)
    marker = "    mp_stack_set_limit(MICROPYTHON_STACK_LIMIT_BYTES);"
    patch_text(stage / RUNTIME, marker, marker + """
    q9_worker_begin(shared->run_id,(unsigned)MP_STATE_THREAD(stack_limit),sizeof(g_heap));""")
    marker = "    if(nlr_push(&nlr) == 0)\n    {"
    patch_text(stage / RUNTIME, marker, marker +
               '\n        if(!strncmp(shared->source,"#q9request",10U)) q9_worker_fill();')
    marker = "    buttons_controller_reset(state, buttons);"
    patch_text(stage / BUTTONS, marker, """    extern unsigned q9_state_bytes, q9_generation, q9_starts;
    void *storage = NULL;
    (void)hk_app_context_state(ctx, &storage, &q9_state_bytes);
    q9_generation = generation;
    ++q9_starts;
""" + marker)
    marker = "    return hk_app_context_teardown_deadline(ctx, &deadline);"
    patch_text(stage / BUTTONS, marker, "    extern unsigned q9_stops;\n    ++q9_stops;\n" + marker)
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    scripts = read_json(FIXTURE)["scripts"]
    code = "\n    ".join(f'else if(!strcmp(verb,"{name}")) src={json.dumps(source)};'
                         for name,source in scripts.items())
    extra = (HERE/"resource_arena.c").read_text() + "\n" + (HERE/"resource_probe.c").read_text()
    patch_text(stage / DEBUG, marker, extra.replace("Q9_SCRIPT_CASES", code) + "\n" + marker +
               "\n    if(q9_command(cmd)) return;")


def build(records: Path):
    identity = read_json(records/"image.json")
    elf = Path(identity["elf"])
    original = binary_digest(elf)
    evidence = build_diagnostic(records, IMAGE, SOURCES, instrument, SUFFIX)
    if original != evidence["release_elf_sha256"] or binary_digest(elf) != original:
        raise ValueError("release ELF changed")
    evidence.update(inputs={name: digest(HERE/name) for name in INPUTS},
                    fixture_sha256=digest(FIXTURE), staged_sources=list(SOURCES),
                    firmware_source_diff_sha256=identity["firmware_source_diff_sha256"])
    write_json(records/"resource-build.json", evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    build(parser.parse_args().records)
