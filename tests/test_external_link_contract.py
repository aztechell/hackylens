import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ExternalLinkContractTests(unittest.TestCase):
    @staticmethod
    def compiler() -> str:
        compiler = shutil.which("gcc") or shutil.which("cc")
        if not compiler:
            raise unittest.SkipTest("host C compiler not installed")
        return compiler

    def test_fake_proves_external_link_state_machine(self) -> None:
        compiler = self.compiler()
        with tempfile.TemporaryDirectory(prefix="hackylens-external-link-") as temp:
            executable = Path(temp) / (
                "external_link_contract.exe" if os.name == "nt"
                else "external_link_contract"
            )
            subprocess.run([
                compiler,
                "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                f"-I{ROOT / 'firmware' / 'include'}",
                f"-I{ROOT / 'tests'}",
                str(ROOT / "tests" / "external_link_contract_harness.c"),
                str(ROOT / "tests" / "external_link_normative_suite.c"),
                str(ROOT / "tests" / "capability_fake_external_link.c"),
                "-o", str(executable),
            ], check=True, cwd=ROOT)
            result = subprocess.run(
                [str(executable)], check=True, cwd=ROOT,
                text=True, capture_output=True, timeout=30,
            )
        self.assertIn(
            "EXTERNAL_LINK_CONTRACT_OK cases=6 normative=1 burst=32 "
            "fixed_capacity=256",
            result.stdout,
        )

    def test_k210_adapter_passes_the_same_normative_suite(self) -> None:
        compiler = self.compiler()
        with tempfile.TemporaryDirectory(prefix="hackylens-k210-external-") as temp:
            executable = Path(temp) / (
                "k210_external_link.exe" if os.name == "nt"
                else "k210_external_link"
            )
            subprocess.run([
                compiler,
                "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                f"-I{ROOT / 'firmware' / 'include'}",
                f"-I{ROOT / 'firmware' / 'src' / 'capabilities'}",
                f"-I{ROOT / 'platforms' / 'k210' / 'hal'}",
                f"-I{ROOT / 'tests'}",
                str(ROOT / "tests" / "k210_external_link_harness.c"),
                str(ROOT / "tests" / "external_link_normative_suite.c"),
                str(ROOT / "firmware" / "src" / "capabilities" /
                    "external_link.c"),
                str(ROOT / "platforms" / "k210" / "capabilities" /
                    "external_link_adapter.c"),
                "-o", str(executable),
            ], check=True, cwd=ROOT)
            result = subprocess.run(
                [str(executable)], check=True, cwd=ROOT,
                text=True, capture_output=True, timeout=30,
            )
        self.assertIn(
            "K210_EXTERNAL_LINK_OK normative=1 target_handoff=1 "
            "uart_loopback=1 "
            "uart=102 i2c_tx=20",
            result.stdout,
        )

    def test_k210_stalled_dma_preserves_staging_and_quarantines(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hackylens-external-retire-") as temp:
            executable = Path(temp) / ("retire.exe" if os.name == "nt" else "retire")
            include_paths = ("firmware/include", "firmware/src/capabilities", "platforms/k210/hal", "tests")
            sources = ("tests/external_link_dma_retirement_harness.c", "firmware/src/capabilities/external_link.c",
                       "platforms/k210/capabilities/external_link_adapter.c", "platforms/k210/hal/hal_external_link.c")
            subprocess.run([self.compiler(), "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                            "-DHAL_EXTERNAL_LINK_TESTING", *(f"-I{ROOT / path}" for path in include_paths),
                            *(str(ROOT / path) for path in sources), "-o", str(executable)], check=True, cwd=ROOT)
            subprocess.run([str(executable)], check=True, cwd=ROOT, timeout=15)

    def test_public_abi_and_fake_are_fixed_capacity(self) -> None:
        compiler = self.compiler()
        source = """
            #include <hackylens/capability/external_link.h>
            _Static_assert(sizeof(hk_external_link_t) <= 24U,
                           "external-link session must stay bounded");
            _Static_assert(sizeof(hk_external_link_op_t) == 8U,
                           "operation token must remain fixed-shape");
            _Static_assert(HK_CAPABILITY_ID_EXTERNAL_LINK == 0x00010004U,
                           "external-link capability ID changed");
            _Static_assert(HK_EXTERNAL_LINK_FEATURES_0_1 == 7U,
                           "external-link 0.1 feature bits changed");
            _Static_assert(HK_EXTERNAL_LINK_TARGET_FILL_BYTE == 0U,
                           "target fill byte changed");
            int main(void) {
                hk_external_link_t session = {0};
                return session.service != 0;
            }
        """
        with tempfile.TemporaryDirectory(
            prefix="hackylens-external-link-abi-"
        ) as temp:
            temporary = Path(temp)
            translation_unit = temporary / "abi.c"
            executable = temporary / ("abi.exe" if os.name == "nt" else "abi")
            fake_object = temporary / "fake.o"
            adapter_object = temporary / "k210_adapter.o"
            translation_unit.write_text(source, encoding="utf-8")
            common = [
                "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror",
                f"-I{ROOT / 'firmware' / 'include'}",
                f"-I{ROOT / 'tests'}",
            ]
            subprocess.run([
                compiler, *common, str(translation_unit), "-o", str(executable),
            ], check=True, cwd=ROOT)
            subprocess.run([str(executable)], check=True, cwd=ROOT)
            subprocess.run([
                compiler, *common, "-c",
                str(ROOT / "tests" / "capability_fake_external_link.c"),
                "-o", str(fake_object),
            ], check=True, cwd=ROOT)
            subprocess.run([
                compiler, *common,
                f"-I{ROOT / 'firmware' / 'src' / 'capabilities'}",
                f"-I{ROOT / 'platforms' / 'k210' / 'hal'}",
                "-c",
                str(ROOT / "platforms" / "k210" / "capabilities" /
                    "external_link_adapter.c"),
                "-o", str(adapter_object),
            ], check=True, cwd=ROOT)
            nm = shutil.which("nm")
            if nm:
                for inspected_object in (fake_object, adapter_object):
                    symbols = subprocess.run(
                        [nm, "-u", str(inspected_object)], check=True,
                        text=True, capture_output=True,
                    ).stdout.lower()
                    for forbidden in (
                        "malloc", "calloc", "realloc", "free", "task", "queue"
                    ):
                        self.assertNotIn(forbidden, symbols)

    def test_public_contract_contains_no_board_routing_identity(self) -> None:
        header = (
            ROOT / "firmware" / "include" / "hackylens" / "capability" /
            "external_link.h"
        ).read_text(encoding="utf-8").lower()
        for forbidden in ("k210", "sen0305", "route_id", "uart_device"):
            self.assertNotIn(forbidden, header)


if __name__ == "__main__":
    unittest.main()
