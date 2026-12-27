"""Measure K210 Camera BMP deadlines on a real FAT32 card from RAM.

Use a fresh records directory with image.json for the staged SD deadline build.
Run once to build, then with --port COM10 to measure or --show to replay.
Add --profile to --port to compare two saves without the deadline stimuli.
These timings do not qualify the 1800 ms deadline.
Build with --full-frame for 320x240 instead of 16x16 and run with --profile.
The probe writes and verifies its own test BMP, then frees its entire chain.
--scan-ms and --scan-sectors are build options for comparing FAT scan slices
on different cards. They never change the script deadline or installed image.
Only the cold and final retry rows are regular timings. DATA and PUBLISH
intentionally wait for expiry inside the measured operation.
close_us covers the camera_close binding call, including client_us. A dash
means the script did not return from close before the forced cancellation.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import textwrap
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.runner.run import read_json, digest
import hkflash
from sky_glide_bench import lines_until, send

STORE = "firmware/src/services/script_sd_store.c"
CAMERA = "firmware/src/services/camera_data_save.c"
DRIVER = "firmware/src/storage/sd_card.c"
DIRECTORY = "firmware/src/storage/fat32_dir.c"
ALLOC = "firmware/src/storage/fat32_alloc.c"
APPEND = "firmware/src/storage/fat32_append.c"
CLIENT = "firmware/src/services/camera_client.c"
PROGRAM = "firmware/src/services/micropython_program.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
BINDINGS = "firmware/src/apps/micropython/micropython_bindings.c"
PROBE = Path(__file__).with_name("sd_camera_deadline_probe.c")
LEGACY_SUFFIX = "-q03-sd-bounded"
SUFFIX = "-q03-sd-profile"
FULL_SUFFIX = "-q03-sd-qvga"
FULL_BYTES = 54 + 320 * 240 * 3
FULL_MS = 45000
SCRIPT_NAME = "q03sd_time.py"
TIMINGS = ("search_us", "write_us", "publish_us", "client_us")
IMAGE = "sd-camera-probe.bin"
BUILD = "sd-camera-build.json"
REPORT = "sd-camera-hardware.json"
SCRIPT = b"""import hackylens as hl
hl.camera_open()
try:
    for i in range(120):
        frame = hl.camera_frame()
        if frame:
            break
        hl.sleep_ms(5)
    assert frame
    print("Q03SD FRAME", frame[1], frame[2])
    hl.camera_save(frame[0], "Q3SDTEST.BMP")
    hl.camera_release(frame[0])
    print("Q03SD SAVED")
finally:
    hl.camera_close()
"""
FIELDS = "mode first last run publish fired commands payloads stops committed timeout pattern removed absent freed".split()
LIMIT_MS = 1800
PROFILE_MS = 7000
SCAN_FIELDS = "start last sectors gaps hint cluster generation".split()
MAX_ATTEMPTS = 6


def instrument(stage: Path, *, full_frame=False, scan_ms=40, scan_sectors=32) -> None:
    if not 1 <= scan_ms <= 80 or not 1 <= scan_sectors <= 32:
        raise ValueError("invalid FAT search bounds")
    width, height = (320, 240) if full_frame else (16, 16)
    patch_text(stage / APPEND, '#define FAT_APPEND_SCAN_SLICE_US 40000U',
               f'#define FAT_APPEND_SCAN_SLICE_US {scan_ms * 1000}U')
    patch_text(stage / APPEND, '#define FAT_APPEND_SCAN_SECTORS 32U',
               f'#define FAT_APPEND_SCAN_SECTORS {scan_sectors}U')
    def before(file, marker, insertion):
        patch_text(stage / file, marker, insertion + '\n' + marker)

    def after(file, marker, insertion):
        patch_text(stage / file, marker, marker + '\n' + insertion)

    def timed(file, marker, phase):
        index = TIMINGS.index(phase)
        indent = marker[:len(marker) - len(marker.lstrip())]
        patch_text(stage / file, marker,
                   f"{indent}extern void qsd_time(unsigned, unsigned);\n"
                   f"{indent}qsd_time({index}U, 1U);\n{marker}\n"
                   f"{indent}qsd_time({index}U, 0U);")

    # Only this diagnostic's reserved name is served directly out of RAM.
    # Keep the normal interpreter start, deadline and run ID handling.
    before(PROGRAM, "#include <stddef.h>", "#include <string.h>")
    source = (stage / PROGRAM).read_text(encoding="utf-8")
    lookup = source[source.index("    fs_result = userfs_mount();"):source.index("    g_program_source[size]")]
    patch_text(stage / PROGRAM, lookup, f'''    if(!strcmp(name, "{SCRIPT_NAME}"))
    {{
        static const char script[] = {json.dumps(SCRIPT.decode("ascii"))};
        _Static_assert(sizeof(script) <= sizeof(g_program_source), "SD probe too large");
        size = sizeof(script) - 1U;
        memcpy(g_program_source, script, size);
    }}
    else
    {{
{textwrap.indent(lookup, "    ")}    }}
''')
    timed(APPEND, "        result = fat_find_free_step_until(&file->search, &cluster, deadline.at_us);",
          "search_us")
    timed(APPEND, "    result = sd_card_write_run_until(fat_cluster_lba(file->cluster) + file->sector_index,\n"
                  "                                     count, source, context, deadline.at_us);", "write_us")
    timed(CAMERA, "        script_sd_result_t result = script_sd_finish_until(&s_save, deadline);", "publish_us")
    timed(CLIENT, "    camera_service_preview_release(&s_frame);\n"
                  "    s_frame = (camera_preview_frame_t){0};\n"
                  "    camera_service_client_stop();\n    s_owner = NULL;", "client_us")
    # Time the round trip on the interpreter core, without changing the
    # original script or charging the diagnostic output to camera_close.
    close = "    (void)binding_call(MICROPYTHON_BINDING_OP_CAMERA_CLOSE, NULL, NULL, 0U, NULL, 0U);"
    before(BINDINGS, close, """    uint64_t start_us = 0U, end_us = 0U;
    hk_result_t clock_status = hk_time_now_us(hk_time_service(), &start_us);""")
    after(BINDINGS, close, r'''    if(clock_status == HK_OK && hk_time_now_us(hk_time_service(), &end_us) == HK_OK &&
       end_us >= start_us)
        mp_printf(&mp_plat_print, "Q03SD CLOSE_US %u\n", (unsigned)(end_us - start_us));''')

    store = stage / STORE
    config = f"\n#define QSD_WIDTH {width}U\n#define QSD_HEIGHT {height}U\n"
    store.write_text(store.read_text(encoding="utf-8") + config + PROBE.read_text(encoding="utf-8"), encoding="utf-8")
    if full_frame:
        begin = "    binding_storage_wait(MICROPYTHON_BINDING_OP_CAMERA_SAVE_BEGIN, args, name, length);"
        end = "    binding_storage_wait(MICROPYTHON_BINDING_OP_CAMERA_SAVE_STEP, NULL, NULL, 0U);"
        before(BINDINGS, begin, """    uint64_t save_start = 0U, save_end = 0U;
    hk_result_t clock_status = hk_time_now_us(hk_time_service(), &save_start);""")
        after(BINDINGS, end, r'''    if(clock_status == HK_OK && hk_time_now_us(hk_time_service(), &save_end) == HK_OK &&
       save_end >= save_start)
        mp_printf(&mp_plat_print, "Q03SD SAVE_US %u\n", (unsigned)(save_end - save_start));''')
    after(ALLOC, '    if(!sd_card_read_block_until(geometry->fat_begin + sector_index, sector, deadline_us))\n        return HK_ERR_IO;',
          '    extern void qsd_scan(uint32_t, uint64_t);\n    qsd_scan(search->next, deadline_us);')
    after(DEBUG, "void debug_uart_handle_command(const char *cmd)\n{", r'''    extern void qsd_command(unsigned);
    if(!strcmp(cmd, "Q03SD DATA") || !strcmp(cmd, "Q03SD PUBLISH") ||
       !strcmp(cmd, "Q03SD RETRY") || !strcmp(cmd, "Q03SD CHECK"))
    {
        qsd_command(cmd[6] == 'D' ? 1U : cmd[6] == 'P' ? 2U : cmd[6] == 'R' ? 3U : 0U);
        return;
    }''')
    # Keep the real lease and encoder. Only the local input is replaced.
    before(CAMERA, '    const photo_source_t source = {', f'''    extern void qsd_step(uint64_t);
    qsd_step(deadline.at_us);
    static uint16_t red[{width * height}] = {{[0 ... {width * height - 1}] = 0xf800U}};
    frame.pixels = red;
    frame.width = {width}U;
    frame.height = {height}U;
    frame.rotate = 0U;''')
    after(BRIDGE, '        result = camera_data_save_step_until(&g_camera_owner, (hk_deadline_t){control->deadline_us});',
          '        extern void qsd_observe(script_sd_result_t);\n        qsd_observe(result);')
    before(DIRECTORY, '    memcpy(&sector_data[offset], entries, (size_t)count * 32U);',
           '    extern void qsd_directory(const uint8_t *, uint64_t);\n    qsd_directory(entries, deadline.at_us);')
    before(DRIVER, '    uint8_t r1 = sd_command(24, arg, 0x01, NULL, 0, 0, deadline);',
           '    extern void qsd_cmd24(void);\n    qsd_cmd24();')
    before(DRIVER, '        uint8_t response = sd_command(25U, arg, 0x01U, NULL, 0U, 0U, deadline);',
           '        extern void qsd_run(uint64_t);\n        qsd_run(deadline);')
    after(DRIVER, '            uint16_t written = 0U;', '            extern void qsd_cmd25(void);\n            qsd_cmd25();')
    after(DRIVER, '                const uint8_t *data = source(context, written);',
          '                extern void qsd_after_encode(unsigned, uint64_t);\n                qsd_after_encode(written, deadline);')
    after(DRIVER, '            uint8_t ready = sd_stop_write_run();',
          '            extern void qsd_stopped(uint8_t);\n            qsd_stopped(ready);')
    before(DRIVER, '    if(sd_spi_xfer_until(0xFF, operation_deadline) < 0 ||',
           '    extern void qsd_payload(void);\n    qsd_payload();')


def fingerprints():
    return {'collector_sha256': digest(Path(__file__)), 'probe_sha256': digest(PROBE),
            'script_sha256': sha256(SCRIPT).hexdigest()}


def build(records, *, full_frame=False, scan_ms=40, scan_sectors=32):
    sources = (STORE, CAMERA, DRIVER, DIRECTORY, DEBUG, BRIDGE, BINDINGS, ALLOC, APPEND, CLIENT, PROGRAM)
    settings = dict(full_frame=full_frame, scan_ms=scan_ms, scan_sectors=scan_sectors)
    result = build_diagnostic(records, IMAGE, sources, lambda stage: instrument(stage, **settings),
                              FULL_SUFFIX if full_frame else SUFFIX)
    write_json(records / BUILD, {**result, **fingerprints(), **settings})


def parse_observation(row, require_scan):
    raw, chain_marker, chain = row['observation'].partition(' CHAIN ')
    row.pop('chain', None)
    if chain_marker:
        if not re.fullmatch(r'[0-9]+( [0-9]+){3}', chain):
            raise ValueError("malformed FAT chain counters")
        row['chain'] = dict(zip(('bytes', 'clusters', 'released', 'reads'), map(int, chain.split()), strict=True))
    raw, timed, values = raw.partition(' TIMES_US ')
    raw, grouped, profile = raw.partition(' GROUPS ')
    result, sep, trace = raw.partition(' SCAN ')
    match = re.fullmatch(r'Q03SD OBS' + r' (\d+)' * len(FIELDS), result)
    if not match:
        raise ValueError("malformed SD observations")
    obs = dict(zip(FIELDS, map(int, match.groups()), strict=True))
    row.pop('timings', None)
    if timed:
        if not (sep and grouped and re.fullmatch(r'[0-9]{1,10}( [0-9]{1,10}){3}', values)):
            raise ValueError("malformed SD timings")
        times = dict(zip(TIMINGS, map(int, values.split()), strict=True))
        # The driver's deadline check runs inside the timer, before CMD25.
        # A rejected write still took time, but must not count as a transfer.
        rejected = (obs['timeout'] and not obs['run'] and not obs['commands'] and
                    not obs['payloads'] and obs['freed'] and obs['absent'])
        if (not times['search_us'] or (not rejected and bool(times['write_us']) != bool(obs['run'])) or
                bool(times['publish_us']) != bool(obs['publish']) or
                (obs['committed'] and not times['client_us'])):
            raise ValueError("SD timings disagree with executed operations")
        closes = [line for line in row['stdout'].splitlines() if line.startswith("Q03SD CLOSE_US")]
        if closes:
            if len(closes) != 1 or not re.fullmatch(r"Q03SD CLOSE_US [0-9]{1,10}", closes[0]):
                raise ValueError("malformed camera close timing")
            times['close_us'] = int(closes[0].split()[-1])
            if times['close_us'] < times['client_us']:
                raise ValueError("camera close shorter than client shutdown")
        if obs['committed']:
            status = row['status']
            # The script call includes the native client shutdown.
            elapsed = sum(times.values()) - (times['client_us'] if closes else 0)
            if elapsed > status['deadline_us'] - status['started_us']:
                raise ValueError("SD timings exceed successful script budget")
        row['timings'] = times
    if require_scan or sep:
        if not re.fullmatch(r'\d+' + r' \d+' * (len(SCAN_FIELDS) - 1), trace):
            raise ValueError("missing or malformed FAT scan")
        scan = dict(zip(SCAN_FIELDS, map(int, trace.split()), strict=True))
        if (scan['start'] < 2 or scan['gaps'] or not scan['sectors'] or
                scan['last'] // 128 != scan['start'] // 128 + scan['sectors'] - 1):
            raise ValueError("non-contiguous FAT scan")
        row['scan'] = scan
        if grouped:
            if not re.fullmatch(r'\d+ \d+ \d+', profile):
                raise ValueError("malformed dispatch profile")
            groups, largest, duration = map(int, profile.split())
            if (not 1 <= largest <= 32 or not duration or not 1 <= groups <= scan['sectors'] or
                    not largest + groups - 1 <= scan['sectors'] <= largest * groups):
                raise ValueError("invalid number of sectors per dispatch")
            row['profile'] = dict(groups=groups, largest=largest, longest_us=duration)
    row['observed'] = obs
    return obs


def check_cold(rows, *, require_success=True):
    if not 1 <= len(rows) <= MAX_ATTEMPTS:
        raise ValueError("invalid cold trial count")
    expected = 2
    success = False
    for row in rows:
        obs = parse_observation(row, True)
        scan, status = row['scan'], row['status']
        if (success or row['limit_ms'] != LIMIT_MS or scan['start'] != expected or
                scan['generation'] != rows[0]['scan']['generation'] or
                obs['mode'] != 3 or obs['fired'] or not obs['absent'] or
                obs['first'] != status['deadline_us'] or obs['last'] != status['deadline_us'] or
                'Q03SD FRAME 320 240' not in row['stdout'].splitlines()):
            raise ValueError("invalid camera retry or discontinuous mount")
        success = (status['runtime_state'], status['exit_reason']) == (4, 1)
        if success:
            if (not scan['cluster'] or scan['cluster'] // 128 != scan['last'] // 128 or
                    obs['run'] != obs['first'] or obs['publish'] != obs['last'] or
                    obs['commands'] != 1 or obs['payloads'] != 2 or obs['stops'] != 1 or
                    any(obs[key] != 1 for key in ('committed', 'pattern', 'removed', 'freed')) or
                    obs['timeout'] or 'Q03SD SAVED' not in row['stdout'].splitlines()):
                raise ValueError("same-budget retry did not publish, verify and release the BMP")
        else:
            if scan['cluster'] and obs['timeout'] and not obs['run'] and obs['freed'] and obs['absent']:
                raise ValueError("save expired after allocation, before CMD25; cluster released")
            expected = (scan['last'] // 128 + 1) * 128
            if ((status['runtime_state'], status['exit_reason']) != (0, 3) or scan['cluster'] or
                    scan['hint'] != expected or 'Q03SD SAVED' in row['stdout'].splitlines() or
                    any(obs[key] for key in ('run', 'publish', 'commands', 'payloads', 'stops',
                                              'committed', 'pattern', 'removed', 'freed'))):
                raise ValueError("timeout outside the free-cluster search")
    if require_success and not success:
        raise ValueError("no completed save within retry bound")
    return success


def check_trial(mode, row, require_scan, *, profile=False, full_frame=False):
    obs = parse_observation(row, require_scan)
    status = row['status']
    deadline = status['deadline_us']
    ok = mode == 3
    expected = dict(mode=mode, commands=1, payloads=1 if mode == 1 else 2, stops=1, committed=int(ok),
                    timeout=int(not ok), pattern=int(ok), removed=int(ok), absent=1, freed=1)
    if full_frame:
        armed = re.fullmatch(r'Q03SD ARMED 3 (\d+)', row.get('arm', ''))
        sectors = int(armed[1]) if armed else 0
        if sectors not in (2, 4, 8, 16, 32, 64, 128):
            raise ValueError("unsupported cluster geometry")
        blocks = (FULL_BYTES + 511) // 512
        clusters = (blocks + sectors - 1) // sectors
        # Four sectors per CMD25, or two on a two-sector cluster. A lone
        # last sector is transferred by CMD24 without a stop token.
        run = min(4, sectors)
        commands = blocks // run + int(blocks % run > 1)
        expected.update(commands=commands, payloads=blocks, stops=commands)
        chain = row.get('chain', {})
        if (chain.get('bytes') != FULL_BYTES or chain.get('clusters') != clusters or
                chain.get('released') != clusters or
                chain.get('reads', 0) < row['scan']['sectors'] + clusters - 1):
            raise ValueError("incomplete full-frame FAT chain or cleanup")
    elif 'chain' in row and row['chain']['bytes'] != 822:
        raise ValueError("wrong BMP size for small-frame trial")
    if any(obs[k] != v for k, v in expected.items()):
        raise ValueError(f"unexpected SD effects in trial {mode}: {obs}")
    # The 7 s cold profile spans multiple binding requests, each capped at
    # min(request deadline, script deadline). Preserve the strict trial rule.
    if not 0 < obs['first'] <= obs['run'] <= obs['last'] <= deadline:
        raise ValueError("data request lost its effective deadline")
    if not profile and obs['run'] != obs['first']:
        raise ValueError("deadline trial changed its first write deadline")
    if obs['publish'] != (0 if mode == 1 else obs['last']):
        raise ValueError("publication deadline mismatch")
    if not ok and not (obs['first'] == obs['last'] == deadline <= obs['fired']):
        raise ValueError("expiry was not driven by the actual run deadline")
    if (ok and obs['fired']) or ('Q03SD SAVED' in row['stdout'].splitlines()) != ok:
        raise ValueError("unexpected publication outcome")
    if (status['runtime_state'], status['exit_reason']) != ((4, 1) if ok else (0, 3)):
        raise ValueError(f"unexpected interpreter outcome: {status}")


def check_profile_row(row, *, full_frame=False):
    check_trial(3, row, True, profile=True, full_frame=full_frame)
    scan = row['scan']
    if (row['limit_ms'] != (FULL_MS if full_frame else PROFILE_MS) or 'close_us' not in row.get('timings', {}) or
            'Q03SD FRAME 320 240' not in row['stdout'].splitlines() or
            scan['cluster'] < 2 or scan['cluster'] // 128 != scan['last'] // 128):
        raise ValueError("incomplete SD profile")
    if full_frame:
        marks = [line for line in row['stdout'].splitlines() if line.startswith("Q03SD SAVE_US")]
        if len(marks) != 1 or not re.fullmatch(r'Q03SD SAVE_US [0-9]{1,10}', marks[0]):
            raise ValueError("missing or malformed save time")
        save = int(marks[0].split()[-1])
        active = sum(row['timings'][key] for key in ('search_us', 'write_us', 'publish_us'))
        status = row['status']
        if save < active or save + row['timings']['close_us'] > status['deadline_us'] - status['started_us']:
            raise ValueError("inconsistent full-frame save time")
        row['save_us'] = save


def check_profile(report):
    rows = report['measurements']
    full = report.get('full_frame', False)
    if (not report.get('userfs_restored') or len(rows) != 2 or report.get('passed') or
            not report.get('hello', {}).get('firmware_version', '').endswith(FULL_SUFFIX if full else SUFFIX)):
        raise ValueError("expected two separate non-qualifying profile measurements")
    for row in rows:
        check_profile_row(row, full_frame=full)
    first, second = (row['scan'] for row in rows)
    if (first['start'] != 2 or second['start'] != first['hint'] or
            first['generation'] != second['generation']):
        raise ValueError("profile did not use one cold and one warm scan on the same mount")


def check(report):
    if report.get('full_frame') or not report.get('userfs_restored') or len(report['trials']) != 3:
        raise ValueError("missing trials or USERFS restoration")
    version = report.get('hello', {}).get('firmware_version', '')
    if version.endswith((LEGACY_SUFFIX, SUFFIX)):
        if not report.get('cold') or any(' GROUPS ' not in row['observation']
                                         for row in report['cold'] + report['trials']):
            raise ValueError("missing cold scan or dispatch profile")
        if version.endswith(SUFFIX) and any(' TIMES_US ' not in row['observation']
                                           for row in report['cold'] + report['trials']):
            raise ValueError("missing SD timings")
    if 'cold' in report:
        check_cold(report['cold'])
        report['resume_verified'] = len(report['cold']) > 1
    for mode, row in enumerate(report['trials'], 1):
        check_trial(mode, row, 'cold' in report)
        if 'cold' in report and (row['scan']['cluster'] < 2 or
                                 row['scan']['generation'] != report['cold'][0]['scan']['generation']):
            raise ValueError("unexpected cluster or remount in deadline trial")
    if version.endswith(SUFFIX):
        for row in report['cold'] + report['trials']:
            if row['observed']['committed'] and 'close_us' not in row['timings']:
                raise ValueError("missing camera close timing")


def show(report):
    if 'measurements' in report:
        check_profile(report)
        print(f"Profile only ({report['measurements'][0]['limit_ms']} ms per run). No deadline qualification.")
        rows = zip(("cold", "warm"), report['measurements'], strict=True)
    else:
        check(report)
        if not report.get('cold') or 'timings' not in report['cold'][0]:
            raise ValueError("legacy observations do not contain phase timings")
        rows = [(f"cold {i}", row) for i, row in enumerate(report['cold'], 1)]
        rows.extend(zip(("DATA (forced)", "PUBLISH (forced)", "retry"), report['trials'], strict=True))
    columns = (*TIMINGS, "close_us")
    print("trial                 sectors  " + "  ".join(f"{key:>11}" for key in columns))
    for label, row in rows:
        if row['profile']['largest'] > report.get('scan_sectors', 32):
            raise ValueError("FAT scan exceeded configured sector count")
        print(f"{label:<20} {row['scan']['sectors']:>8}  " +
              "  ".join(f"{row['timings'].get(key, '-'):>11}" for key in columns))
        if report.get('full_frame'):
            print(f"  320x240 BMP: {row['save_us'] / 1e6:.3f} s, "
                  f"{FULL_BYTES * 1e6 / (1024 * row['save_us']):.1f} KiB/s, "
                  f"{row['chain']['released']} clusters released")


def collect(records, port, *, profile=False):
    if (records / REPORT).exists():
        raise FileExistsError("use a fresh records directory for a new SD trial")
    identity = read_json(records/'image.json')
    built = read_json(records/BUILD)
    full = built.get('full_frame', False)
    if full and not profile:
        raise ValueError("full-frame images are for --profile only")
    suffix = FULL_SUFFIX if full else SUFFIX
    release = Path(identity['image'])
    board = identity['board']
    att = read_json(release.with_suffix('.attestation.json'))
    version = att['firmware_version']
    if (board != 'huskylens-sen0305' or board != att['board_id'] or
            not binary_digest(release) == built['image_sha256'] == identity['image_sha256'] == att['image']['sha256'] or
            binary_digest(Path(identity['elf'])) != built['release_elf_sha256'] or
            binary_digest(records/IMAGE) != built['diagnostic_sha256'] or
            any(built[k] != v for k,v in fingerprints().items())):
        raise ValueError("SD diagnostic identity mismatch")
    name = SCRIPT_NAME
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if name in original or (state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("manual script running or name already taken")
    size = '320x240' if full else '16x16'
    report = {**identity, **built, 'cold': [], 'trials': [], 'pattern': f'{size} RGB565 red via real BMP24 encoder',
              'path':'/PYDATA/Q3SDTEST.BMP', 'passed':False}
    if profile:
        report['measurements'] = []
    def debug(cmd, pattern):
        with hkflash.open_runtime_serial(hkflash.require_serial(),port,115200,timeout=0.08) as link:
            send(link, 'Q03SD ' + cmd)
            return lines_until(link, pattern, timeout=60 if full and cmd == 'CHECK' else 6)[-1]
    try:
        load_ram(port,board,records/IMAGE,records/'sd-camera-ram.log')
        with session(port, board, version+suffix) as (client, report['hello']):
            if files(client) != original:
                raise ValueError("USERFS changed before SD trials")
        cold = not profile
        while (len(report['measurements']) < 2 if profile else cold or len(report['trials']) < 3):
            mode = 3 if profile or cold else len(report['trials']) + 1
            verb = ('DATA', 'PUBLISH', 'RETRY')[mode - 1]
            arm = debug(verb, r'Q03SD (?:BLOCKED|ARMED \d+ \d+)')
            if not arm.startswith(f'Q03SD ARMED {mode} '):
                raise ValueError(f"SD card unusable or test filename in use: {arm}")
            row = {'arm':arm, 'limit_ms':LIMIT_MS if cold or mode < 3 else FULL_MS if full else PROFILE_MS}
            group = 'measurements' if profile else 'cold' if cold else 'trials'
            report[group].append(row)
            with session(port,board,version+suffix) as (client,_):
                run_id=client.run(name,time_limit_ms=row['limit_ms'])
                status=observe(client,lambda s:s.run_id==run_id and s.runtime_state not in ACTIVE,
                               timeout=max(10, row['limit_ms'] / 1000 + 3))
                client.poll(0.2)
                row.update(status=asdict(status), stdout=output(client,run_id))
            for _ in range(300 if full else 20):
                row['observation']=debug('CHECK',r'Q03SD (?:BUSY|OBS .+)')
                if row['observation'] != 'Q03SD BUSY':
                    break
                time.sleep(0.1)
            print(verb,status.runtime_state,status.exit_reason,row['observation'],flush=True)
            if status.source_bytes != len(SCRIPT):
                raise ValueError("unexpected RAM script size")
            if profile:
                check_profile_row(row, full_frame=full)
                continue
            if cold:
                cold = not check_cold(report['cold'], require_success=len(report['cold']) == MAX_ATTEMPTS)
                continue
            obs = parse_observation(row, True)
            if (obs['absent'], obs['freed']) != (1, 1):
                raise ValueError("unconfirmed SD cleanup; stopping further writes")
    finally:
        try:
            restore(port,board)
            with session(port,board,version) as (client,_):
                report['userfs_restored']=files(client)==original
        finally:
            write_json(records/REPORT,report)
    show(report)
    report['profile_verified' if profile else 'passed'] = True
    write_json(records/REPORT,report)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('records',type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--port')
    action.add_argument('--show', action='store_true', help='verify and print existing phase timings offline')
    parser.add_argument('--profile', action='store_true', help='time cold and warm saves only (no deadline score)')
    parser.add_argument('--full-frame', action='store_true', help='build the 320x240 BMP profile')
    parser.add_argument('--scan-ms', type=int, help='build with a 1..80 ms FAT scan slice (default: 40)')
    parser.add_argument('--scan-sectors', type=int, help='build with a 1..32 FAT sector cap (default: 32)')
    args=parser.parse_args()
    if args.profile and not args.port:
        parser.error("--profile requires --port")
    if (args.port or args.show) and (args.full_frame or args.scan_ms is not None or args.scan_sectors is not None):
        parser.error("specify frame size and FAT scan settings at build time")
    if args.port:
        collect(args.records,args.port,profile=args.profile)
    elif args.show:
        show(read_json(args.records / REPORT))
    else:
        build(args.records, full_frame=args.full_frame, scan_ms=40 if args.scan_ms is None else args.scan_ms,
              scan_sectors=32 if args.scan_sectors is None else args.scan_sectors)
