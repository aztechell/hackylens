import importlib.util
import datetime
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "hackylens_build_firmware", ROOT / "tools" / "build_firmware.py"
)
assert SPEC is not None and SPEC.loader is not None
BUILD_FIRMWARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD_FIRMWARE)
PACKAGE_SPEC = importlib.util.spec_from_file_location(
    "hackylens_package_release", ROOT / "tools" / "package_release.py"
)
assert PACKAGE_SPEC is not None and PACKAGE_SPEC.loader is not None
PACKAGE_RELEASE = importlib.util.module_from_spec(PACKAGE_SPEC)
PACKAGE_SPEC.loader.exec_module(PACKAGE_RELEASE)
HKFLASH_SPEC = importlib.util.spec_from_file_location(
    "hackylens_hkflash", ROOT / "tools" / "hkflash.py"
)
assert HKFLASH_SPEC is not None and HKFLASH_SPEC.loader is not None
HKFLASH = importlib.util.module_from_spec(HKFLASH_SPEC)
HKFLASH_SPEC.loader.exec_module(HKFLASH)
SYMBOL_SPEC = importlib.util.spec_from_file_location(
    "hackylens_check_firmware_symbols",
    ROOT / "tools" / "check_firmware_symbols.py",
)
assert SYMBOL_SPEC is not None and SYMBOL_SPEC.loader is not None
CHECK_SYMBOLS = importlib.util.module_from_spec(SYMBOL_SPEC)
SYMBOL_SPEC.loader.exec_module(CHECK_SYMBOLS)


class BuildContractsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = BUILD_FIRMWARE.load_board("huskylens-sen0305")

    def test_generated_config_uses_canonical_version(self):
        expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            BUILD_FIRMWARE.write_config(stage, set())
            config = (stage / "hk_config.h").read_text(encoding="utf-8")
        self.assertIn(f'#define HACKYLENS_VERSION "{expected}"', config)
        self.assertIn("#define HK_MICROPYTHON_WDT_FAULT_INJECTION 0", config)

    def test_public_sdk_and_capability_headers_are_staged_and_included(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory) / "stage"
            stage.mkdir()
            BUILD_FIRMWARE.copy_tree_files(
                ROOT / "firmware" / "include",
                stage / "firmware" / "include",
            )
            BUILD_FIRMWARE.copy_tree_files(
                ROOT / "sdk" / "include",
                stage / "sdk" / "include",
            )
            BUILD_FIRMWARE.write_project_cmake(stage, None, self.board)
            project = (stage / "project.cmake").read_text(encoding="utf-8")
            common = (
                stage / "firmware" / "include" / "hackylens" /
                "capability" / "common.h"
            )
            self.assertTrue(common.is_file())
            context = (
                stage / "sdk" / "include" / "hackylens" / "app" / "context.h"
            )
            self.assertTrue(context.is_file())
            self.assertIn("firmware/include", project.replace("\\", "/"))
            self.assertIn("sdk/include", project.replace("\\", "/"))

    def test_private_owner_binding_wraps_existing_menu_lifecycle(self):
        app_header = (ROOT / "firmware" / "src" / "core" / "hk_app.h").read_text(
            encoding="utf-8"
        )
        menu = (ROOT / "firmware" / "src" / "core" / "hk_menu.c").read_text(
            encoding="utf-8"
        )
        startup = (
            ROOT / "firmware" / "src" / "runtime" / "firmware_startup.c"
        ).read_text(encoding="utf-8")
        self.assertNotIn("hk_owner_t", app_header)
        self.assertIn("s_owner_hooks.exit(app, reason)", menu)
        self.assertIn("s_owner_hooks.enter(app, input)", menu)
        self.assertIn("menu_owner_hooks_set(&owner_hooks)", startup)
        self.assertIn("app_runtime_integration_open(app, input)", startup)

    def test_v2_enter_releases_ui_display_before_runtime_open(self):
        startup = (
            ROOT / "firmware" / "src" / "runtime" / "firmware_startup.c"
        ).read_text(encoding="utf-8")
        enter = startup.index("firmware_app_enter")
        exit_fn = startup.index("firmware_app_exit")
        self.assertIn("hk_ui_display_release();", startup[enter:exit_fn])
        self.assertLess(
            startup[enter:exit_fn].index("hk_ui_display_release();"),
            startup[enter:exit_fn].index("app_runtime_integration_open("),
        )
        self.assertIn("hk_ui_display_prepare()", startup[exit_fn:])

    def test_v2_render_budget_covers_k210_full_frame_present(self):
        manifest = (ROOT / "tools" / "app_manifest.py").read_text(
            encoding="utf-8"
        )
        adapter = (
            ROOT / "platforms" / "k210" / "capabilities" / "display_adapter.c"
        ).read_text(encoding="utf-8")
        ui = (ROOT / "firmware" / "src" / "ui" / "display_binding.c").read_text(
            encoding="utf-8"
        )
        main = (ROOT / "firmware" / "src" / "runtime" / "hk_main.c").read_text(
            encoding="utf-8"
        )
        self.assertIn("PLACEHOLDER_RENDER_BUDGET_US = 500_000", manifest)
        self.assertIn('table.get("tick_budget_ms", tick_ms)', manifest)
        self.assertIn("#define K210_DISPLAY_MAX_PRESENT_US 500000U", adapter)
        self.assertIn("#define UI_DISPLAY_PRESENT_TIMEOUT_US 500000ULL", ui)
        self.assertIn("[APP] poll failed result=%d", main)

    def test_firmware_runtime_injects_direct_time_binding(self):
        integration = (
            ROOT / "firmware" / "src" / "runtime" /
            "app_runtime_integration.c"
        ).read_text(encoding="utf-8")
        self.assertIn(
            ".time = s_integration.time",
            integration,
        )

        self.assertIn("s_integration.time = hk_time_service();", integration)
        self.assertNotIn("hk_time_acquire", integration)

    def test_wdt_fault_injection_is_explicit_and_test_build_only(self):
        expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            BUILD_FIRMWARE.write_config(stage, set(), True)
            config = (stage / "hk_config.h").read_text(encoding="utf-8")
        self.assertIn("#define HK_MICROPYTHON_WDT_FAULT_INJECTION 1", config)
        self.assertIn(f'#define HACKYLENS_VERSION "{expected}-wdtfi"', config)

    def test_release_partition_check_does_not_claim_build_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(b"arbitrary small bytes")
            PACKAGE_RELEASE.validate_release_firmware(image, self.board)

    def test_build_package_and_flasher_share_canonical_partition(self):
        flash = self.board.flash
        partitions = self.board.partitions
        firmware = PACKAGE_RELEASE.partition_by_name(partitions, "firmware")
        expected_limit = firmware["offset"] + firmware["size"]
        self.assertEqual(
            HKFLASH.firmware_erase_length(
                1,
                flash_address=firmware["offset"],
                firmware_flash_limit=expected_limit,
                flash_erase_size=flash["erase_size"],
            ),
            flash["erase_size"],
        )

    def test_flasher_rejects_payload_past_firmware_partition(self):
        flash = self.board.flash
        partitions = self.board.partitions
        firmware = PACKAGE_RELEASE.partition_by_name(partitions, "firmware")
        address = firmware["offset"]
        limit = address + firmware["size"]
        call = lambda size: HKFLASH.firmware_erase_length(
            size,
            flash_address=address,
            firmware_flash_limit=limit,
            flash_erase_size=flash["erase_size"],
        )
        self.assertEqual(call(firmware["size"]), firmware["size"])
        with self.assertRaisesRegex(ValueError, "canonical partition"):
            call(firmware["size"] + 1)
        with self.assertRaisesRegex(ValueError, "empty"):
            call(0)

    def test_release_output_rejects_stray_fault_image(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "hackylens-wdtfi.bin").write_bytes(b"danger")
            with self.assertRaisesRegex(SystemExit, "unexpected files"):
                PACKAGE_RELEASE.ensure_allowlisted_output(
                    output, {"hackylens-v0.2.0.bin"}
                )

    def test_release_output_rejects_symlink_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "release"
            output.mkdir()
            external = root / "external.bin"
            external.write_bytes(b"must remain unchanged")
            linked = output / "hackylens.bin"
            try:
                linked.symlink_to(external)
            except (OSError, NotImplementedError) as exc:
                linked.write_bytes(b"placeholder")
                with mock.patch.object(Path, "is_symlink", return_value=True):
                    with self.assertRaisesRegex(
                        SystemExit, "must not be a symlink"
                    ):
                        PACKAGE_RELEASE.validate_output_paths(output, [linked])
            else:
                with self.assertRaisesRegex(SystemExit, "must not be a symlink"):
                    PACKAGE_RELEASE.validate_output_paths(output, [linked])
            self.assertEqual(external.read_bytes(), b"must remain unchanged")

    def test_generated_dependency_manifest_lists_actual_embed_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            embed = Path(directory)
            (embed / "py").mkdir()
            (embed / "port").mkdir()
            (embed / "py" / "runtime.c").write_text("", encoding="utf-8")
            (embed / "port" / "embed_util.c").write_text("", encoding="utf-8")
            (embed / "port" / "mphalport.c").write_text("", encoding="utf-8")
            manifest = PACKAGE_RELEASE.firmware_dependency_manifest(
                "0.2.0", embed
            )
        dependencies = manifest["dependencies"]
        self.assertEqual(dependencies[0]["revision"], PACKAGE_RELEASE.MICROPYTHON_REVISION)
        self.assertEqual(
            dependencies[0]["included_source_files"],
            ["port/embed_util.c", "py/runtime.c"],
        )
        self.assertEqual(dependencies[1]["revision"], PACKAGE_RELEASE.LITTLEFS_REVISION)

    def test_firmware_symbol_feature_gate(self):
        symbols = {
            "mp_embed_init",
            "mp_builtin_max_obj",
            "mp_builtin_min_obj",
            "mp_builtin_sum_obj",
            "micropython_runtime_start",
            "hmpy_session_begin",
            "userfs_mount",
        }
        groups = CHECK_SYMBOLS.verify(symbols, "present")
        self.assertTrue(all(groups.values()))
        CHECK_SYMBOLS.verify({"main", "camera_tick"}, "absent")
        with self.assertRaisesRegex(ValueError, "leaked symbols"):
            CHECK_SYMBOLS.verify(symbols, "absent")
        with self.assertRaisesRegex(ValueError, "missing symbol groups"):
            CHECK_SYMBOLS.verify({"mp_embed_init"}, "present")
        with self.assertRaisesRegex(ValueError, "missing required symbols"):
            CHECK_SYMBOLS.verify(
                {
                    "mp_embed_init",
                    "micropython_runtime_start",
                    "hmpy_session_begin",
                    "userfs_mount",
                },
                "present",
            )

    def test_invalid_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            version_file = Path(directory) / "VERSION"
            version_file.write_text('0.2.0"\\n#define BAD 1', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                BUILD_FIRMWARE.read_firmware_version(version_file)

    def test_native_iterator_patch_applies_to_pinned_runtime(self):
        source = ROOT / "_deps" / "micropython" / "py" / "runtime.c"
        if not source.is_file():
            self.skipTest("pinned MicroPython checkout is not bootstrapped")
        if shutil.which("git") is None:
            self.skipTest("git is unavailable")
        (ROOT / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "build") as directory:
            package = Path(directory)
            (package / "py").mkdir()
            shutil.copy2(source, package / "py" / "runtime.c")
            BUILD_FIRMWARE.apply_micropython_native_poll_patch(package)
            patched = (package / "py" / "runtime.c").read_text(encoding="utf-8")
        self.assertEqual(patched.count("MICROPY_PORT_ITERNEXT_HOOK"), 2)
        self.assertIn(
            "mp_obj_t mp_iternext_allow_raise(mp_obj_t o_in) {\n"
            "    MICROPY_PORT_ITERNEXT_HOOK",
            patched,
        )
        self.assertIn(
            "mp_obj_t mp_iternext(mp_obj_t o_in) {\n"
            "    MICROPY_PORT_ITERNEXT_HOOK",
            patched,
        )

    def test_watchdog_reset_cause_guards_startup(self):
        watchdog = (ROOT / "platforms" / "k210" / "hal" / "hal_watchdog.c").read_text(
            encoding="utf-8"
        )
        autostart = (
            ROOT / "firmware" / "src" / "controllers" / "autostart_controller.c"
        ).read_text(encoding="utf-8")
        app = (
            ROOT / "firmware" / "src" / "apps" / "micropython" /
            "micropython_app.c"
        ).read_text(encoding="utf-8")
        self.assertNotIn("SYSCTL_RESET_SOC", watchdog)
        self.assertIn("SYSCTL_RESET_STATUS_WDT1", watchdog)
        self.assertIn("WDT_DEVICE_1", watchdog)
        self.assertIn("hal_watchdog_force_reset", watchdog)
        self.assertNotIn("wdt_feed", watchdog)
        self.assertNotIn("wdt_clear_interrupt", watchdog)
        self.assertIn("hal_watchdog_reset_detected()", autostart)
        self.assertIn("boot_internal_watchdog_reset_detected()", app)
        enter = app.split("void micropython_enter", 1)[1].split(
            "void micropython_exit", 1
        )[0]
        self.assertNotIn("micropython_program_run_file", enter)
        self.assertNotIn("micropython_runtime_start", enter)
        self.assertIn("WDT RECOVERY: PREVIOUS RUN RESET", enter)

    def test_micropython_terminal_handoff_is_ordered_and_preserves_ticket(self):
        runtime = (
            ROOT / "firmware" / "src" / "services" /
            "micropython_runtime.c"
        ).read_text(encoding="utf-8")
        executor = (
            ROOT / "firmware" / "src" / "services" /
            "core1_executor.c"
        ).read_text(encoding="utf-8")

        complete = executor.split(
            "uint8_t core1_executor_complete(uint32_t ticket)", 1
        )[1].split("uint8_t core1_executor_wait", 1)[0]
        load = complete.index("completed = control->complete_ticket;")
        self.assertGreater(
            complete.index("__sync_synchronize();", load),
            load,
            "completion observation must acquire worker publications",
        )

        worker = runtime.split(
            "static void micropython_worker(void *context)", 1
        )[1].split("uint8_t micropython_runtime_start", 1)[0]
        terminal = worker.index(
            "if(shared->exit_reason == MICROPYTHON_EXIT_COMPLETE)"
        )
        self.assertLess(worker.index("mp_embed_deinit();"), terminal)
        self.assertLess(terminal, worker.rindex("__sync_synchronize();"))

        start = runtime.split(
            "uint8_t micropython_runtime_start", 1
        )[1].split("uint8_t micropython_runtime_request_stop", 1)[0]
        busy_guard = start.index("if(micropython_state_active(shared->state) || g_ticket)")
        self.assertLess(busy_guard, start.index("if(!source || !length"))
        self.assertLess(busy_guard, start.index("micropython_capability_bridge_prepare"))

        poll = runtime.split(
            "void micropython_runtime_poll(void)", 1
        )[1].split("void micropython_runtime_get_status", 1)[0]
        self.assertIn("uint8_t executor_done = core1_executor_complete(g_ticket);", poll)
        self.assertIn("g_cleanup_pending && (executor_done || !micropython_state_active(shared->state))", poll)
        self.assertLess(poll.index("g_cleanup_pending = 0U;"),
                        poll.index("micropython_capability_bridge_cleanup();"))
        self.assertRegex(poll, r"if\(executor_done\)\s+g_ticket = 0U;")

    def test_micropython_build_date_is_pinned_to_dependency_revision(self):
        # Restoring os.environ in place deletes inherited empty Git values
        # from the Windows process environment used by later subprocesses.
        inherited = dict(BUILD_FIRMWARE.os.environ, SOURCE_DATE_EPOCH="1")
        with mock.patch.object(BUILD_FIRMWARE.os, "environ", inherited):
            environment = BUILD_FIRMWARE.micropython_build_environment()

        epoch = BUILD_FIRMWARE.MICROPYTHON_SOURCE_DATE_EPOCH
        self.assertEqual(environment["SOURCE_DATE_EPOCH"], epoch)
        self.assertNotEqual(epoch, "1")
        self.assertEqual(
            datetime.datetime.fromtimestamp(
                int(epoch), datetime.timezone.utc
            ).date().isoformat(),
            "2026-04-06",
        )


class K210ElfLayoutTests(unittest.TestCase):
    def check_layout(self, entry, start, heap_start=0x80400000, heap_end=0x80600000):
        data = bytearray(512)
        struct.pack_into('<16sHHIQQQIHHHHHH', data, 0,
                         b'\x7fELF\x02\x01' + bytes(10), 2, 243, 1, entry,
                         64, 128, 0, 64, 56, 1, 64, 3, 0)
        struct.pack_into('<IIQQQQQQ', data, 64, 1, 5, 0, 0x80000000,
                         0x80000000, 512, 512, 8)
        names = b'\0_start\0_heap_start\0_heap_end\0'
        struct.pack_into('<IIQQQQIIQQ', data, 192, 0, 3, 0, 0, 320, len(names), 0, 0, 1, 0)
        struct.pack_into('<IIQQQQIIQQ', data, 256, 0, 2, 0, 0, 352, 96, 1, 0, 8, 24)
        data[320:320 + len(names)] = names
        struct.pack_into('<IBBHQQ', data, 376, 1, 0, 0, 1, start, 0)
        struct.pack_into('<IBBHQQ', data, 400, names.index(b'_heap_start'), 0, 0, 0xfff1, heap_start, 0)
        struct.pack_into('<IBBHQQ', data, 424, names.index(b'_heap_end'), 0, 0, 0xfff1, heap_end, 0)
        with tempfile.TemporaryDirectory() as directory:
            elf = Path(directory) / 'fixture.elf'
            elf.write_bytes(data)
            BUILD_FIRMWARE.validate_k210_elf_layout(elf)

    def test_reset_entry_at_raw_image_base(self):
        self.check_layout(0x80000000, 0x80000000)

    def test_c_function_preceding_reset_entry_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'unsafe K210 raw boot layout'):
            self.check_layout(0x80000068, 0x80000068)

    def test_entry_header_cannot_hide_displaced_start_symbol(self):
        with self.assertRaisesRegex(RuntimeError, 'unsafe K210 raw boot layout'):
            self.check_layout(0x80000000, 0x80000068)

    def test_stacks_must_leave_a_heap(self):
        for start in (0x80600000, 0x80600040):
            with self.subTest(heap_start=start), self.assertRaisesRegex(RuntimeError, 'invalid K210 heap'):
                self.check_layout(0x80000000, 0x80000000, heap_start=start)


if __name__ == "__main__":
    unittest.main()
