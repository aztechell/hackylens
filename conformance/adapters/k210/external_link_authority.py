"""Observe External Link claims and maintenance commands from both app routes."""

import argparse
import json
from pathlib import Path
import re
import secrets

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe as observe_run, output
from conformance.oracle import external_link_authority
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware

import hkflash
from hmpy_client import open_serial_transport
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/external_link_authority.json"
SERVICE = "firmware/src/services/external_link_service.c"
PERSISTENCE = "firmware/src/services/settings_persistence.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
SOURCES = (
    SERVICE,
    "firmware/src/services/external_link_service.h",
    "firmware/src/services/settings_service.c",
    "firmware/src/services/settings_service.h",
    "firmware/src/apps/settings/settings_menu.c",
)
IMAGE = "external-link-claim.bin"
BUILD_REPORT = "external-link-claim-build.json"
HARDWARE_REPORT = "external-link-claim-hardware.json"
SUFFIX = "-q03-external-claim"
INFO = r"HKLINKINFO mode=(UART|I2C) pins=(\S+) uart=(\d+) i2c=0x32 .*"
OBSERVE = r"Q03EXTOBS (?:\d+ ){7}\d+"
TRY = b'''import hackylens as hl

try:
    hl.i2c_read(0x52, 1)
except RuntimeError as error:
    print("Q03EXTTRY", str(error))
else:
    print("Q03EXTTRY unexpected")
'''
HOLD = b'''import hackylens as hl

try:
    result = hl.i2c_read(0x52, 1)
except OSError as error:
    print("Q03EXTHOLD ready io", str(error))
except RuntimeError as error:
    if str(error) != "binding timeout":
        raise
    print("Q03EXTHOLD ready io", str(error))
else:
    print("Q03EXTHOLD ready read", len(result))
hl.sleep_ms(8500)
hl.uart_init(115200)
print("Q03EXTHOLD retained", len(hl.uart_read(1)))
'''


def instrument(stage):
    path = stage / SERVICE
    path.write_text(path.read_text(encoding="utf-8") + r'''

#include "external_link_scan.h"

extern unsigned q03_external_setting_marks(void);

void q03_external_observe(void)
{
    const hk_external_link_t *session = g_borrower ? g_borrower : &g_link;
    uint32_t mode = HK_EXTERNAL_LINK_MODE_UNCONFIGURED;
    const hk_result_t result = hk_external_link_get_mode(session, &mode);
    printf("Q03EXTOBS %u %u %u %u %u %u %u %u\r\n", (unsigned)(g_borrower != NULL),
           (unsigned)mode, (unsigned)g_transport, (unsigned)g_uart_baud,
           (unsigned)settings_external_link_transport(), (unsigned)settings_external_link_uart_speed(),
           (unsigned)settings_external_link_connector(), q03_external_setting_marks());
    if(result != HK_OK)
        printf("Q03EXTMODE ERROR %d\r\n", (int)result);
}

void q03_external_probe_scan(void)
{
    external_link_scan_t scan = {0};
    external_link_scan_start(&scan);
    printf("Q03EXTSCAN %d %u\r\n", (int)scan.result, (unsigned)(scan.link.service != NULL));
    external_link_scan_stop(&scan);
}
''', encoding="utf-8")
    patch_text(stage / PERSISTENCE, "void settings_storage_save_now(void)\n{",
               "void settings_storage_save_now(void)\n{\n    return; /* Keep settings in RAM for this probe. */")
    patch_text(stage / PERSISTENCE, "void settings_mark_dirty(uint8_t immediate)\n{", r'''
static unsigned q03_external_marks;
unsigned q03_external_setting_marks(void) { return q03_external_marks; }

void settings_mark_dirty(uint8_t immediate)
{
    q03_external_marks++;
''')
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, r'''extern void q03_external_observe(void);
extern void q03_external_probe_scan(void);

''' + marker + r'''
    if(strcmp(cmd, "Q03EXTOBS") == 0)
    {
        q03_external_observe();
        return;
    }
    if(strcmp(cmd, "Q03EXTSCAN") == 0)
    {
        q03_external_probe_scan();
        return;
    }
''')


def staged_sources(identity):
    stage = build_firmware.find_sdk() / "src" / Path(identity["elf"]).name
    return {path: digest(stage / path) for path in SOURCES}


def build(records):
    sources = staged_sources(read_json(records / "image.json"))
    report = build_diagnostic(records, IMAGE, (SERVICE, PERSISTENCE, DEBUG), instrument, SUFFIX)
    report["production_sources"] = sources
    report["probe_sha256"] = digest(Path(__file__))
    write_json(records / BUILD_REPORT, report)


def observe(link, evidence, phase):
    line = command(link, "Q03EXTOBS", OBSERVE)[-1]
    evidence[phase] = line
    return tuple(map(int, line.split()[1:]))


def rejected_commands(link, board):
    fixture = read_json(FIXTURE)
    commands = fixture["base_diagnostics"] + fixture["connector_diagnostics"].get(board, [])
    results = {}
    for verb in commands:
        results[verb] = command(link, verb, r"HKLINK(?: ERROR .*|INFO .*)")[-1]
    results["scan"] = command(link, "Q03EXTSCAN", r"Q03EXTSCAN -?\d+ \d+")[-1]
    return results


def check_rejected(results):
    assert results["scan"] == "Q03EXTSCAN -6 0", results
    assert all(outcome == "HKLINK ERROR BUSY" for name, outcome in results.items() if name != "scan"), results


def stdout(client, run_id, pattern, timeout=6):
    observe_run(client, lambda _: any(re.fullmatch(pattern, line)
                                      for line in output(client, run_id).splitlines()), timeout)
    return output(client, run_id).splitlines()


def exercise(link, board, version, report, names):
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    client, report["hello"] = open_device(link, board, version)
    try:
        for name, source in zip(names, (TRY, HOLD), strict=True):
            client.upload(name, source)
    finally:
        client.close()

    command(link, "HKLINK115200", INFO)
    command(link, "HKLINKI2C", INFO)
    base = observe(link, report, "initial_default")
    assert base[:6] == (0, 3, 1, 115200, 1, 1), base
    command(link, "HKAPP uart-logger", "HKAPP OK")
    native = observe(link, report, "native_before")
    assert native == (1, 1, *base[2:]), native
    report["native_diagnostics"] = rejected_commands(link, board)
    check_rejected(report["native_diagnostics"])
    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(names[0], time_limit_ms=5000)
        report["script_conflict"] = stdout(client, run_id, "Q03EXTTRY binding busy")
    finally:
        client.close()
    assert observe(link, report, "native_after") == native
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    assert observe(link, report, "native_released") == base

    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(names[1], time_limit_ms=18000)
        report["script_ready"] = stdout(client, run_id, r"Q03EXTHOLD ready (?:io .*|read \d+)")
    finally:
        client.close()
    script = observe(link, report, "script_before")
    assert script == (1, 2, *base[2:]), script
    report["native_conflict"] = command(link, "HKAPP uart-logger", r"HKAPP (?:OK|ERROR)")
    assert report["native_conflict"][-1] == "HKAPP ERROR"
    assert any(line.endswith("result=-6") for line in report["native_conflict"])
    report["script_diagnostics"] = rejected_commands(link, board)
    check_rejected(report["script_diagnostics"])
    assert observe(link, report, "script_after") == script
    client, _ = open_device(link, board, version)
    try:
        report["script_retained"] = stdout(client, run_id, r"Q03EXTHOLD retained [01]", timeout=12)
    finally:
        client.close()
    assert observe(link, report, "script_released") == base

    command(link, "HKAPP uart-logger", "HKAPP OK")
    assert observe(link, report, "native_retry") == native
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    line = command(link, "HKLINK9600", INFO)[-1]
    report["accepted_after_release"] = line
    assert re.fullmatch(INFO, line).groups()[::2] == ("UART", "9600")
    accepted = observe(link, report, "configured_after_release")
    assert accepted[:6] == (0, 1, 0, 9600, 0, 0) and accepted[-1] == base[-1] + 1


def serial_info(port):
    with open_serial_transport(hkflash.require_serial(), port, 115200, timeout=0.07, write_timeout=5) as link:
        return re.fullmatch(INFO, command(link, "HKLINKINFO", INFO)[-1]).groups()


def run(records, port):
    identity = read_json(records / "image.json")
    board = identity["board"]
    version = read_json(Path(identity["image"]).with_suffix(".attestation.json"))["firmware_version"]
    report = read_json(records / BUILD_REPORT)
    if (report["image_sha256"] != identity["image_sha256"]
            or report["diagnostic_sha256"] != binary_digest(records / IMAGE)):
        raise ValueError("the External Link diagnostic differs from the recorded build")
    report.update(board=board, collector_sha256=binary_digest(Path(__file__)))
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("manual script is active")
    names = tuple(f"q03ext_{secrets.token_hex(3)}.py" for _ in range(2))
    if any(name in original for name in names):
        raise RuntimeError("temporary filename exists")
    previous = serial_info(port)
    try:
        load_ram(port, board, records / IMAGE, records / "external-link-claim-ram.log")
        with open_serial_transport(hkflash.require_serial(), port, 115200, timeout=0.07, write_timeout=5) as link:
            exercise(link, board, version + SUFFIX, report, names)
            report["passed"] = True
    finally:
        restore(port, board)
        try:
            with session(port, board, version) as (client, _):
                installed = {entry.name for entry in client.list_files()}
                for name in names:
                    if name in installed:
                        client.delete(name)
                report["userfs_restored"] = files(client) == original
            report["original_link_settings_restored"] = serial_info(port) == previous
        finally:
            write_json(records / HARDWARE_REPORT, report)
    assert report["userfs_restored"] and report["original_link_settings_restored"]
    print(f"{board}: External Link conflicts and resumed defaults verified", flush=True)


def attach(records: Path, bundle: Path) -> None:
    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    build_report = read_json(records / BUILD_REPORT)
    hardware = read_json(records / HARDWARE_REPORT)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    if (any(identity[field] != target[field] for field in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or identity["revision"] != manifest["implementation_revision"]
            or attestation["board_id"] != identity["board"]
            or attestation["image"]["sha256"] != binary_digest(image)
            or identity["image_sha256"] != attestation["image"]["sha256"]
            or build_report["image_sha256"] != identity["image_sha256"]
            or build_report["release_elf_sha256"] != binary_digest(Path(identity["elf"]))
            or build_report["diagnostic_sha256"] != binary_digest(records / IMAGE)
            or build_report["production_sources"] != staged_sources(identity)
            or hardware["hello"]["firmware_version"] != attestation["firmware_version"] + SUFFIX
            or any(hardware.get(key) != value for key, value in build_report.items())):
        raise ValueError("the External Link trial differs from the exact release and diagnostic artifacts")
    fixture = read_json(FIXTURE)
    fixture_sha = digest(FIXTURE)
    event = {**hardware, "event": "external_link_authority", "fixture_sha256": fixture_sha,
             "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"]}
    target["external_link_authority"] = {**build_report, "collector_sha256": hardware["collector_sha256"]}
    external_link_authority.check(fixture, [event], target, fixture_sha)
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["fixtures_sha256"][FIXTURE.stem] = fixture_sha
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{identity['board']}: External Link ownership trial attached", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if args.port:
        run(args.records, args.port)
    if args.bundle:
        attach(args.records, args.bundle)
    if args.port is None and args.bundle is None:
        build(args.records)


if __name__ == "__main__":
    main()
