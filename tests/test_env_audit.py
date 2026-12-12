"""Unit tests for scripts/env_audit.py (P0-T01).

The parsers and the threshold logic are pure and are tested directly. Probes
that talk to the operating system are tested with their subprocess and lookup
seams replaced, so the suite is deterministic: it never launches real tools,
reads the registry, or writes outside a temporary directory. Mocks exist in
this test module only; scripts/env_audit.py itself contains none.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import cast
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import env_audit  # noqa: E402

REAL_NVIDIA_SMI_QUERY_LINE = "NVIDIA GeForce RTX 3050 6GB Laptop GPU, 6144, 0, 6001, 610.78"
REAL_NVIDIA_SMI_UMD_BANNER = (
    "+-----------------------------------------------------------------------------------------+\n"
    "| NVIDIA-SMI 610.78                 KMD Version: 610.78        CUDA UMD Version: 13.3     |\n"
    "+-----------------------------------------+------------------------+----------------------+\n"
)
LEGACY_NVIDIA_SMI_BANNER = "| NVIDIA-SMI 552.44   Driver Version: 552.44   CUDA Version: 12.8     |"


def setUpModule() -> None:
    logging.disable(logging.CRITICAL)


def tearDownModule() -> None:
    logging.disable(logging.NOTSET)


def completed(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def build_pe_bytes(subsystem: int) -> bytes:
    """Build the header of a minimal PE image carrying the given subsystem code."""
    pe_offset = 0x80
    dos_header = bytearray(pe_offset)
    dos_header[0:2] = b"MZ"
    struct.pack_into("<I", dos_header, 0x3C, pe_offset)
    header = bytearray(4 + 20 + 68 + 2)
    header[0:4] = b"PE\0\0"
    struct.pack_into("<H", header, 4 + 20, 0x10B)
    struct.pack_into("<H", header, 4 + 20 + 68, subsystem)
    return bytes(dos_header + header)


def make_audit(**overrides: object) -> dict[str, object]:
    """Return a contract-valid audit document, with optional top-level overrides."""
    toolchains: dict[str, object] = {
        name: {"found": True, "path": rf"C:\tools\{name}.exe", "version": f"{name} 1.0"}
        for name in env_audit.TOOLCHAIN_NAMES
    }
    toolchains["python"] = {"found": True, "path": r"C:\Python\python.exe", "version": "Python 3.14.6"}
    audit: dict[str, object] = {
        "timestamp": "2026-12-12T11:00:00+07:00",
        "os": {
            "system": "Windows",
            "release": "11",
            "version": "10.0.26200",
            "build_number": 26200,
            "supports_wasapi_process_loopback": True,
        },
        "cpu_memory": {
            "processor": "13th Gen Intel(R) Core(TM) i7-13620H",
            "logical_cores": 16,
            "ram_total_gb": 15.71,
            "disk_d_free_gb": 663.08,
        },
        "gpu": {
            "nvidia_smi_found": True,
            "cuda_version": "13.3",
            "devices": [
                {
                    "name": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
                    "vram_total_mb": 6144,
                    "vram_used_mb": 0,
                    "vram_free_mb": 6001,
                    "driver_version": "610.78",
                }
            ],
            "vram_headroom_ok": True,
        },
        "toolchains": toolchains,
        "audio_devices": [{"name": "Speakers", "status": "OK", "manufacturer": "Test"}],
        "zcode_automation": {
            "cli_available": False,
            "executable": None,
            "recommended_automation_mode": "GUI_RELAY",
            "details": "none",
        },
    }
    audit.update(overrides)
    return audit


def set_python_probe(audit: dict[str, object], **fields: object) -> dict[str, object]:
    toolchains = cast(dict[str, object], audit["toolchains"])
    cast(dict[str, object], toolchains["python"]).update(fields)
    return audit


def set_free_disk_gb(audit: dict[str, object], free_gb: object) -> dict[str, object]:
    cast(dict[str, object], audit["cpu_memory"])["disk_d_free_gb"] = free_gb
    return audit


class NvidiaSmiParserTests(unittest.TestCase):
    def test_parse_csv_single_gpu_from_real_output(self) -> None:
        devices = env_audit.parse_nvidia_smi_csv(REAL_NVIDIA_SMI_QUERY_LINE + "\n")
        self.assertEqual(
            devices,
            [
                {
                    "name": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
                    "vram_total_mb": 6144,
                    "vram_used_mb": 0,
                    "vram_free_mb": 6001,
                    "driver_version": "610.78",
                }
            ],
        )

    def test_parse_csv_keeps_valid_gpus_and_drops_malformed_lines(self) -> None:
        csv_text = "\n".join(
            [
                REAL_NVIDIA_SMI_QUERY_LINE,
                "",
                "   ",
                "a line without enough commas",
                "Broken GPU, not-a-number, 0, 1, 1.0",
                "Second GPU, 8192, 10, 8182, 555.12",
            ]
        )
        devices = env_audit.parse_nvidia_smi_csv(csv_text)
        self.assertEqual([device["name"] for device in devices], ["NVIDIA GeForce RTX 3050 6GB Laptop GPU", "Second GPU"])
        self.assertEqual([device["vram_total_mb"] for device in devices], [6144, 8192])

    def test_parse_csv_of_empty_text_returns_no_devices(self) -> None:
        self.assertEqual(env_audit.parse_nvidia_smi_csv(""), [])


class CudaVersionParserTests(unittest.TestCase):
    def test_parse_legacy_cuda_version_label(self) -> None:
        self.assertEqual(env_audit.parse_cuda_version(LEGACY_NVIDIA_SMI_BANNER), "12.8")

    def test_parse_cuda_umd_version_label_from_real_driver_610_banner(self) -> None:
        self.assertEqual(env_audit.parse_cuda_version(REAL_NVIDIA_SMI_UMD_BANNER), "13.3")

    def test_parse_banner_without_cuda_label_returns_none(self) -> None:
        self.assertIsNone(env_audit.parse_cuda_version("| NVIDIA-SMI 610.78    KMD Version: 610.78 |\n"))
        self.assertIsNone(env_audit.parse_cuda_version(""))

    def test_legacy_label_wins_when_banner_has_both(self) -> None:
        both = LEGACY_NVIDIA_SMI_BANNER[:-1] + " CUDA UMD Version: 13.3 |"
        self.assertEqual(env_audit.parse_cuda_version(both), "12.8")


class AudioEndpointParserTests(unittest.TestCase):
    def test_single_object_quirk_becomes_a_list_of_one(self) -> None:
        raw = '{"Name":"Realtek High Definition Audio","Status":"OK","Manufacturer":"Realtek"}'
        endpoints = env_audit.parse_audio_endpoints_json(raw)
        self.assertEqual(endpoints, [{"name": "Realtek High Definition Audio", "status": "OK", "manufacturer": "Realtek"}])

    def test_array_stays_a_list_of_the_same_length(self) -> None:
        raw = '[{"Name":"A","Status":"OK","Manufacturer":"X"},{"Name":"B","Status":"Error","Manufacturer":"Y"}]'
        endpoints = env_audit.parse_audio_endpoints_json(raw)
        self.assertEqual([endpoint["name"] for endpoint in endpoints], ["A", "B"])
        self.assertEqual(endpoints[1]["status"], "Error")

    def test_empty_blank_and_malformed_payloads_return_no_endpoints(self) -> None:
        for raw in ("", "   \r\n", "not json at all", "[{\"Name\":"):
            with self.subTest(raw=raw):
                self.assertEqual(env_audit.parse_audio_endpoints_json(raw), [])

    def test_missing_fields_and_non_object_items_are_handled(self) -> None:
        raw = '[{"NAME":"Intel(R) Smart Sound","manufacturer":"Intel"}, "noise", 42, null, {}]'
        endpoints = env_audit.parse_audio_endpoints_json(raw)
        self.assertEqual(
            endpoints,
            [
                {"name": "Intel(R) Smart Sound", "status": "Unknown", "manufacturer": "Intel"},
                {"name": "Unknown", "status": "Unknown", "manufacturer": "Unknown"},
            ],
        )

    def test_byte_order_mark_before_a_single_object_is_tolerated(self) -> None:
        endpoints = env_audit.parse_audio_endpoints_json('\ufeff{"Name":"BOM Device","Status":"OK","Manufacturer":"M"}')
        self.assertEqual(len(endpoints), 1)
        self.assertEqual(endpoints[0]["name"], "BOM Device")


class WindowsBuildTests(unittest.TestCase):
    def test_parse_windows_build(self) -> None:
        for version_text, expected in (
            ("10.0.22631", 22631),
            ("10.0.20348", 20348),
            ("10.0.26200.4061", 26200),
            (" 10.0.19045 ", 19045),
            ("5.15.0-generic", None),
            ("11", None),
            ("", None),
        ):
            with self.subTest(version_text=version_text):
                self.assertEqual(env_audit.parse_windows_build(version_text), expected)

    def test_wasapi_process_loopback_requires_build_20348(self) -> None:
        for version_text, expected_support, expected_release in (
            ("10.0.20347", False, "10"),
            ("10.0.20348", True, "10"),
            ("10.0.19045", False, "10"),
            ("10.0.21999", True, "10"),
            ("10.0.22000", True, "11"),
            ("10.0.26200", True, "11"),
        ):
            with self.subTest(version_text=version_text), mock.patch.object(
                env_audit.platform, "system", return_value="Windows"
            ), mock.patch.object(env_audit.platform, "version", return_value=version_text):
                os_info = env_audit.probe_os()
            self.assertEqual(os_info["build_number"], env_audit.parse_windows_build(version_text))
            self.assertIs(os_info["supports_wasapi_process_loopback"], expected_support)
            self.assertEqual(os_info["release"], expected_release)

    def test_unparseable_windows_build_disables_loopback_without_raising(self) -> None:
        with mock.patch.object(env_audit.platform, "system", return_value="Windows"), mock.patch.object(
            env_audit.platform, "version", return_value="not-a-version"
        ):
            os_info = env_audit.probe_os()
        self.assertIsNone(os_info["build_number"])
        self.assertIs(os_info["supports_wasapi_process_loopback"], False)

    def test_non_windows_os_never_claims_loopback_support(self) -> None:
        with mock.patch.object(env_audit.platform, "system", return_value="Linux"), mock.patch.object(
            env_audit.platform, "version", return_value="10.0.26200"
        ), mock.patch.object(env_audit.platform, "release", return_value="6.8.0"):
            os_info = env_audit.probe_os()
        self.assertEqual(os_info["system"], "Linux")
        self.assertIs(os_info["supports_wasapi_process_loopback"], False)
        self.assertEqual(os_info["release"], "6.8.0")


class RunCommandTests(unittest.TestCase):
    def test_subprocess_run_receives_the_mandatory_safety_arguments(self) -> None:
        fake_run = mock.Mock(return_value=completed("ok"))
        with mock.patch.object(env_audit.subprocess, "run", fake_run):
            result = env_audit.run_command(["tool", "--version"])
        self.assertEqual(fake_run.call_args.args[0], ["tool", "--version"])
        kwargs = fake_run.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 8.0)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")
        self.assertEqual((result.returncode, result.stdout), (0, "ok"))

    def test_timeout_is_reported_through_the_exit_code(self) -> None:
        expired = subprocess.TimeoutExpired(cmd=["tool"], timeout=8.0, output="partial output", stderr="")
        with mock.patch.object(env_audit.subprocess, "run", side_effect=expired):
            result = env_audit.run_command(["tool"])
        self.assertEqual(result.returncode, env_audit.EXIT_CODE_TIMEOUT)
        self.assertEqual(result.stdout, "partial output")

    def test_launch_failure_is_reported_through_the_exit_code(self) -> None:
        with mock.patch.object(env_audit.subprocess, "run", side_effect=OSError("not a valid Win32 application")):
            result = env_audit.run_command(["tool"])
        self.assertEqual(result.returncode, env_audit.EXIT_CODE_LAUNCH_FAILED)
        self.assertIn("not a valid Win32 application", result.stderr)

    def test_stalled_cleanup_is_abandoned_after_the_grace_period(self) -> None:
        release = threading.Event()

        def stall(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            release.wait(timeout=10.0)
            return completed("too late")

        with mock.patch.object(env_audit.subprocess, "run", side_effect=stall), mock.patch.object(
            env_audit, "SUBPROCESS_GRACE_S", 0.1
        ):
            started = time.perf_counter()
            result = env_audit.run_command(["stalled-tool"], timeout=0.05)
            elapsed = time.perf_counter() - started
        release.set()
        self.assertEqual(result.returncode, env_audit.EXIT_CODE_TIMEOUT)
        self.assertLess(elapsed, 1.0)


class ProbeCommandTests(unittest.TestCase):
    def test_missing_executable_without_fallback_is_not_found(self) -> None:
        fake_run = mock.Mock()
        with mock.patch.object(env_audit.shutil, "which", return_value=None), mock.patch.object(
            env_audit, "run_command", fake_run
        ):
            probe = env_audit.probe_command("no-such-tool-xyz", ["--version"])
        self.assertEqual(probe, {"found": False, "path": None, "version": None})
        fake_run.assert_not_called()

    def test_missing_on_path_falls_back_to_an_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fallback = Path(tmp) / "fallback-tool.exe"
            fallback.write_bytes(b"")
            fake_run = mock.Mock(return_value=completed("fallback-tool 9.9\n"))
            with mock.patch.object(env_audit.shutil, "which", return_value=None), mock.patch.object(
                env_audit, "run_command", fake_run
            ):
                probe = env_audit.probe_command("fallback-tool", ["--version"], [fallback])
        self.assertEqual(probe, {"found": True, "path": str(fallback), "version": "fallback-tool 9.9"})
        fake_run.assert_called_once_with([str(fallback), "--version"])

    def test_missing_fallback_path_still_means_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(env_audit.shutil, "which", return_value=None):
                probe = env_audit.probe_command("absent-tool", ["--version"], [Path(tmp) / "absent-tool.exe"])
        self.assertEqual(probe, {"found": False, "path": None, "version": None})

    def test_version_is_the_first_cleaned_output_line(self) -> None:
        fake_run = mock.Mock(return_value=completed(" \x1b[32mcmake version 3.31.6\x1b[0m  \n\nCMake suite maintained"))
        with mock.patch.object(env_audit.shutil, "which", return_value="cmake"), mock.patch.object(env_audit, "run_command", fake_run):
            probe = env_audit.probe_command("cmake", ["--version"])
        self.assertEqual(probe["version"], "cmake version 3.31.6")
        self.assertTrue(probe["found"])

    def test_stderr_is_used_when_stdout_is_empty(self) -> None:
        fake_run = mock.Mock(return_value=completed("", stderr="version from stderr\n"))
        with mock.patch.object(env_audit.shutil, "which", return_value="tool"), mock.patch.object(env_audit, "run_command", fake_run):
            probe = env_audit.probe_command("tool", ["--version"])
        self.assertEqual(probe["version"], "version from stderr")

    def test_non_zero_exit_keeps_the_tool_but_drops_the_version(self) -> None:
        fake_run = mock.Mock(return_value=completed("looks like a version", returncode=1))
        with mock.patch.object(env_audit.shutil, "which", return_value="tool"), mock.patch.object(env_audit, "run_command", fake_run):
            probe = env_audit.probe_command("tool", ["--version"])
        self.assertEqual(probe, {"found": True, "path": "tool", "version": None})

    def test_python_version_banner_is_parsed(self) -> None:
        self.assertEqual(env_audit.parse_python_version("Python 3.14.6"), (3, 14))
        self.assertEqual(env_audit.parse_python_version("Python 3.9.18"), (3, 9))
        self.assertIsNone(env_audit.parse_python_version("3.14.6"))
        self.assertIsNone(env_audit.parse_python_version(""))


class PeSubsystemTests(unittest.TestCase):
    def test_gui_and_console_images_are_told_apart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gui_exe = Path(tmp) / "Desktop.exe"
            console_exe = Path(tmp) / "cli.exe"
            gui_exe.write_bytes(build_pe_bytes(2))
            console_exe.write_bytes(build_pe_bytes(3))
            self.assertEqual(env_audit.read_pe_subsystem(gui_exe), env_audit.IMAGE_SUBSYSTEM_WINDOWS_GUI)
            self.assertEqual(env_audit.read_pe_subsystem(console_exe), 3)

    def test_non_pe_and_unreadable_files_yield_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text_file = Path(tmp) / "zcode.cmd"
            truncated = Path(tmp) / "truncated.exe"
            wrong_signature = Path(tmp) / "wrong.exe"
            text_file.write_text("@echo off\r\n", encoding="utf-8")
            truncated.write_bytes(build_pe_bytes(2)[:64])
            wrong_signature.write_bytes(b"MZ" + b"\x00" * 62 + b"XX\0\0" + b"\x00" * 94)
            for path in (text_file, truncated, wrong_signature, Path(tmp) / "missing.exe"):
                with self.subTest(path=path.name):
                    self.assertIsNone(env_audit.read_pe_subsystem(path))


class ZcodeProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_gui_desktop_shell_is_reported_but_never_launched(self) -> None:
        gui_shell = self.root / "ZCode.exe"
        gui_shell.write_bytes(build_pe_bytes(2))
        fake_run = mock.Mock()
        with mock.patch.object(env_audit, "_zcode_candidate_paths", return_value=[gui_shell]), mock.patch.object(
            env_audit, "run_command", fake_run
        ):
            probe = env_audit.probe_zcode_cli()
        self.assertIs(probe["cli_available"], False)
        self.assertIsNone(probe["executable"])
        self.assertEqual(probe["recommended_automation_mode"], "GUI_RELAY")
        self.assertIn(str(gui_shell), str(probe["details"]))
        fake_run.assert_not_called()

    def test_console_executable_answering_help_enables_cli_bridge(self) -> None:
        cli_exe = self.root / "zcode-cli.exe"
        cli_exe.write_bytes(build_pe_bytes(3))
        fake_run = mock.Mock(return_value=completed("Usage: zcode [options] [command]\n"))
        with mock.patch.object(env_audit, "_zcode_candidate_paths", return_value=[cli_exe]), mock.patch.object(
            env_audit, "run_command", fake_run
        ):
            probe = env_audit.probe_zcode_cli()
        self.assertIs(probe["cli_available"], True)
        self.assertEqual(probe["executable"], str(cli_exe))
        self.assertEqual(probe["recommended_automation_mode"], "CLI_BRIDGE")
        self.assertIn("Usage: zcode", str(probe["details"]))
        fake_run.assert_called_once_with([str(cli_exe), "--help"])

    def test_console_executable_that_fails_help_means_gui_relay(self) -> None:
        cli_exe = self.root / "zcode.exe"
        cli_exe.write_bytes(build_pe_bytes(3))
        with mock.patch.object(env_audit, "_zcode_candidate_paths", return_value=[cli_exe]), mock.patch.object(
            env_audit, "run_command", return_value=completed("", returncode=1)
        ):
            probe = env_audit.probe_zcode_cli()
        self.assertIs(probe["cli_available"], False)
        self.assertEqual(probe["recommended_automation_mode"], "GUI_RELAY")
        self.assertIn("exit code 1", str(probe["details"]))

    def test_no_candidate_at_all_means_gui_relay(self) -> None:
        with mock.patch.object(env_audit, "_zcode_candidate_paths", return_value=[]):
            probe = env_audit.probe_zcode_cli()
        self.assertEqual(probe["recommended_automation_mode"], "GUI_RELAY")
        self.assertIn("No 'zcode' / 'zcode-cli'", str(probe["details"]))

    def test_candidate_lookup_prefers_path_and_removes_duplicates(self) -> None:
        def fake_which(name: str, path: str | None = None) -> str | None:
            if path is None:
                return r"C:\bin\zcode.cmd" if name == "zcode" else None
            return r"C:\Apps\ZCode\ZCode.exe" if name == "zcode" else None

        with mock.patch.object(env_audit.shutil, "which", side_effect=fake_which), mock.patch.object(
            env_audit, "_zcode_search_roots", return_value=[Path(r"C:\Apps\ZCode"), Path(r"C:\apps\zcode")]
        ):
            candidates = env_audit._zcode_candidate_paths()
        self.assertEqual(candidates, [Path(r"C:\bin\zcode.cmd"), Path(r"C:\Apps\ZCode\ZCode.exe")])


class MsvcProbeTests(unittest.TestCase):
    VSWHERE = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    WITH_VC_TOOLS = json.dumps(
        [
            {
                "installationPath": r"C:\Program Files\Microsoft Visual Studio\2022\Community",
                "catalog": {"productDisplayVersion": "17.14.37"},
            }
        ]
    )
    WITHOUT_VC_TOOLS = json.dumps(
        [
            {
                "displayName": "Visual Studio Community 2022",
                "installationPath": r"C:\Program Files\Microsoft Visual Studio\2022\Community",
                "catalog": {"productDisplayVersion": "17.14.37"},
            }
        ]
    )

    def test_vswhere_reporting_vc_tools_means_found(self) -> None:
        with mock.patch.object(env_audit, "_vswhere_executable", return_value=self.VSWHERE), mock.patch.object(
            env_audit, "run_command", return_value=completed(self.WITH_VC_TOOLS)
        ) as fake_run:
            probe = env_audit.probe_msvc()
        self.assertEqual(
            probe,
            {
                "found": True,
                "path": r"C:\Program Files\Microsoft Visual Studio\2022\Community",
                "version": "17.14.37",
            },
        )
        self.assertIn("Microsoft.VisualStudio.Component.VC.Tools.x86.x64", fake_run.call_args.args[0])

    def test_visual_studio_without_vc_tools_is_not_found_and_is_explained(self) -> None:
        fake_run = mock.Mock(side_effect=[completed("[]"), completed(self.WITHOUT_VC_TOOLS)])
        with mock.patch.object(env_audit, "_vswhere_executable", return_value=self.VSWHERE), mock.patch.object(
            env_audit, "run_command", fake_run
        ), mock.patch.object(env_audit, "_which", return_value=None):
            probe = env_audit.probe_msvc()
        self.assertEqual(probe, {"found": False, "path": None, "version": None})
        self.assertEqual(fake_run.call_count, 2)

    def test_cl_on_path_is_the_fallback_when_vswhere_is_absent(self) -> None:
        with mock.patch.object(env_audit, "_vswhere_executable", return_value=None), mock.patch.object(
            env_audit, "_which", return_value=r"C:\BuildTools\cl.exe"
        ):
            probe = env_audit.probe_msvc()
        self.assertEqual(probe, {"found": True, "path": r"C:\BuildTools\cl.exe", "version": None})

    def test_nothing_installed_means_not_found(self) -> None:
        with mock.patch.object(env_audit, "_vswhere_executable", return_value=None), mock.patch.object(
            env_audit, "_which", return_value=None
        ):
            probe = env_audit.probe_msvc()
        self.assertEqual(probe, {"found": False, "path": None, "version": None})


class GpuProbeTests(unittest.TestCase):
    def test_missing_nvidia_smi_yields_an_empty_gpu_section(self) -> None:
        with mock.patch.object(env_audit, "_nvidia_smi_executable", return_value=None):
            gpu = env_audit.probe_nvidia_gpu()
        self.assertEqual(gpu, {"nvidia_smi_found": False, "cuda_version": None, "devices": [], "vram_headroom_ok": False})

    def test_real_query_and_umd_banner_are_combined(self) -> None:
        fake_run = mock.Mock(side_effect=[completed(REAL_NVIDIA_SMI_QUERY_LINE + "\n"), completed(REAL_NVIDIA_SMI_UMD_BANNER)])
        with mock.patch.object(env_audit, "_nvidia_smi_executable", return_value="nvidia-smi"), mock.patch.object(
            env_audit, "run_command", fake_run
        ):
            gpu = env_audit.probe_nvidia_gpu()
        self.assertIs(gpu["nvidia_smi_found"], True)
        self.assertEqual(gpu["cuda_version"], "13.3")
        self.assertEqual(len(cast(list[object], gpu["devices"])), 1)
        self.assertIs(gpu["vram_headroom_ok"], True)
        self.assertEqual(fake_run.call_args_list[0].args[0][-1], "--format=csv,noheader,nounits")

    def test_headroom_follows_the_vram_budget_threshold(self) -> None:
        replies = [completed(REAL_NVIDIA_SMI_QUERY_LINE + "\n"), completed("")]
        with mock.patch.object(env_audit, "_nvidia_smi_executable", return_value="nvidia-smi"), mock.patch.object(
            env_audit, "run_command", side_effect=replies
        ):
            tight = env_audit.probe_nvidia_gpu(env_audit.AuditThresholds(vram_budget_mb=8000))
        self.assertIs(tight["vram_headroom_ok"], False)
        self.assertIsNone(tight["cuda_version"])

    def test_failing_query_means_nvidia_smi_is_not_usable(self) -> None:
        with mock.patch.object(env_audit, "_nvidia_smi_executable", return_value="nvidia-smi"), mock.patch.object(
            env_audit, "run_command", return_value=completed("", returncode=9)
        ) as fake_run:
            gpu = env_audit.probe_nvidia_gpu()
        self.assertEqual(gpu, {"nvidia_smi_found": False, "cuda_version": None, "devices": [], "vram_headroom_ok": False})
        fake_run.assert_called_once()


class MemoryAndDiskTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows-only probe")
    def test_windows_reports_physical_memory_and_the_real_cpu_name(self) -> None:
        self.assertGreater(env_audit.read_total_physical_memory_bytes() or 0, 1024**3)
        self.assertNotEqual(env_audit.read_processor_name(), "Unknown")

    def test_free_disk_space_is_a_positive_number_of_gb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            free_gb = env_audit.read_free_disk_gb(Path(tmp))
        self.assertIsNotNone(free_gb)
        self.assertGreater(free_gb or 0.0, 0.0)

    def test_unreadable_volume_is_reported_as_unknown(self) -> None:
        with mock.patch.object(env_audit.shutil, "disk_usage", side_effect=OSError("drive not ready")):
            self.assertIsNone(env_audit.read_free_disk_gb(Path("D:/BTL")))


class SchemaValidationTests(unittest.TestCase):
    def test_contract_valid_document_has_no_violations(self) -> None:
        self.assertEqual(env_audit.validate_audit_schema(make_audit()), [])

    def test_missing_or_unexpected_top_level_keys_are_rejected(self) -> None:
        audit = make_audit()
        del audit["gpu"]
        audit["surprise"] = 1
        errors = env_audit.validate_audit_schema(audit)
        self.assertTrue(any("gpu" in error and "missing" in error for error in errors))
        self.assertTrue(any("surprise" in error for error in errors))

    def test_wrong_field_types_are_rejected(self) -> None:
        audit = make_audit()
        cast(dict[str, object], audit["os"])["build_number"] = "26200"
        cast(dict[str, object], audit["cpu_memory"])["logical_cores"] = True
        cast(dict[str, object], audit["zcode_automation"])["recommended_automation_mode"] = "CLI"
        cast(list[dict[str, object]], cast(dict[str, object], audit["gpu"])["devices"])[0].pop("driver_version")
        cast(dict[str, object], audit["toolchains"]).pop("winget")
        errors = env_audit.validate_audit_schema(audit)
        self.assertTrue(any("os.build_number" in error for error in errors))
        self.assertTrue(any("cpu_memory.logical_cores" in error for error in errors))
        self.assertTrue(any("zcode_automation.recommended_automation_mode" in error for error in errors))
        self.assertTrue(any("gpu.devices[0].driver_version is missing" in error for error in errors))
        self.assertTrue(any("toolchains.winget" in error for error in errors))

    def test_executable_must_agree_with_cli_available(self) -> None:
        audit = make_audit()
        zcode = cast(dict[str, object], audit["zcode_automation"])
        zcode["cli_available"] = True
        self.assertTrue(any("executable" in error for error in env_audit.validate_audit_schema(audit)))
        zcode["cli_available"] = False
        zcode["executable"] = "C:\\ZCode.exe"
        self.assertTrue(any("executable" in error for error in env_audit.validate_audit_schema(audit)))

    def test_timestamp_without_utc_offset_is_rejected(self) -> None:
        errors = env_audit.validate_audit_schema(make_audit(timestamp="2026-12-12T11:00:00"))
        self.assertTrue(any("timestamp" in error for error in errors))

    def test_collect_builds_a_contract_valid_document_in_contract_key_order(self) -> None:
        sections = make_audit()
        patches = (
            mock.patch.object(env_audit, "probe_os", return_value=sections["os"]),
            mock.patch.object(env_audit, "probe_cpu_memory", return_value=sections["cpu_memory"]),
            mock.patch.object(env_audit, "probe_nvidia_gpu", return_value=sections["gpu"]),
            mock.patch.object(env_audit, "collect_toolchains", return_value=sections["toolchains"]),
            mock.patch.object(env_audit, "probe_windows_audio_endpoints", return_value=sections["audio_devices"]),
            mock.patch.object(env_audit, "probe_zcode_cli", return_value=sections["zcode_automation"]),
        )
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            audit = env_audit.collect_environment_audit(Path("D:/BTL"))
        self.assertEqual(list(audit), list(env_audit.AUDIT_TOP_LEVEL_KEYS))
        self.assertEqual(env_audit.validate_audit_schema(audit), [])


class CriticalChecksTests(unittest.TestCase):
    def test_valid_audit_passes_every_gate(self) -> None:
        self.assertEqual(env_audit.evaluate_critical_checks(make_audit()), [])

    def test_python_gate_requires_3_10_or_newer(self) -> None:
        old = env_audit.evaluate_critical_checks(set_python_probe(make_audit(), version="Python 3.9.18"))
        self.assertTrue(any("Python 3.9" in failure for failure in old))
        self.assertEqual(env_audit.evaluate_critical_checks(set_python_probe(make_audit(), version="Python 3.10.0")), [])
        self.assertEqual(env_audit.evaluate_critical_checks(set_python_probe(make_audit(), version="Python 3.14.6")), [])

    def test_python_gate_fails_when_python_is_missing_or_unreadable(self) -> None:
        missing = env_audit.evaluate_critical_checks(set_python_probe(make_audit(), found=False, version=None))
        self.assertTrue(any("python" in failure for failure in missing))
        unreadable = env_audit.evaluate_critical_checks(set_python_probe(make_audit(), version="3.14.6"))
        self.assertTrue(any("python" in failure for failure in unreadable))

    def test_disk_gate_requires_15_gb_free(self) -> None:
        low = env_audit.evaluate_critical_checks(set_free_disk_gb(make_audit(), 14.99))
        self.assertTrue(any("Free disk space" in failure for failure in low))
        self.assertEqual(env_audit.evaluate_critical_checks(set_free_disk_gb(make_audit(), 15.0)), [])
        unknown = env_audit.evaluate_critical_checks(set_free_disk_gb(make_audit(), None))
        self.assertTrue(any("could not be determined" in failure for failure in unknown))

    def test_gpu_and_windows_gates(self) -> None:
        audit = make_audit()
        cast(dict[str, object], audit["gpu"])["devices"] = []
        cast(dict[str, object], audit["os"])["system"] = "Linux"
        failures = env_audit.evaluate_critical_checks(audit)
        self.assertTrue(any("No NVIDIA GPU" in failure for failure in failures))
        self.assertTrue(any("Windows" in failure for failure in failures))

    def test_fully_broken_machine_reports_exactly_one_failure_per_gate(self) -> None:
        audit = make_audit()
        cast(dict[str, object], audit["os"])["system"] = "Linux"
        cast(dict[str, object], audit["gpu"])["devices"] = []
        cast(dict[str, object], audit["cpu_memory"])["disk_d_free_gb"] = None
        failures = env_audit.evaluate_critical_checks(set_python_probe(audit, found=False, version=None))
        self.assertEqual(len(failures), len(env_audit.CRITICAL_CHECK_LABELS))


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_writes_ascii_safe_utf8_json_and_exits_zero_when_all_gates_pass(self) -> None:
        audit = make_audit()
        unicode_name = "Loa® 台北"
        cast(list[dict[str, object]], audit["audio_devices"])[0]["name"] = unicode_name
        output = self.root / "nested" / "audit.json"
        stdout = io.StringIO()
        with mock.patch.object(env_audit, "collect_environment_audit", return_value=audit), contextlib.redirect_stdout(stdout):
            exit_code = env_audit.main(["--output", str(output)])
        self.assertEqual(exit_code, 0)
        raw_bytes = output.read_bytes()
        self.assertTrue(raw_bytes.isascii())
        self.assertNotIn(b"\r", raw_bytes)
        self.assertEqual(raw_bytes.decode("utf-8"), json.dumps(audit, indent=2) + "\n")
        reloaded = cast(dict[str, object], json.loads(raw_bytes.decode("utf-8")))
        self.assertEqual(cast(list[dict[str, object]], reloaded["audio_devices"])[0]["name"], unicode_name)
        self.assertIn("all 4 critical checks PASS", stdout.getvalue())

    def test_exits_one_and_lists_each_failed_gate_on_stderr(self) -> None:
        audit = set_free_disk_gb(set_python_probe(make_audit(), version="Python 3.9.2"), 1.5)
        stderr = io.StringIO()
        with mock.patch.object(env_audit, "collect_environment_audit", return_value=audit), contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(stderr):
            exit_code = env_audit.main(["--output", str(self.root / "audit.json")])
        self.assertEqual(exit_code, 1)
        self.assertIn("CRITICAL CHECKS FAILED", stderr.getvalue())
        self.assertIn("Python 3.9", stderr.getvalue())
        self.assertIn("Free disk space is 1.50 GB", stderr.getvalue())
        self.assertTrue((self.root / "audit.json").is_file())

    def test_refuses_to_write_a_document_that_violates_the_contract(self) -> None:
        audit = make_audit()
        del audit["audio_devices"]
        output = self.root / "audit.json"
        stderr = io.StringIO()
        with mock.patch.object(env_audit, "collect_environment_audit", return_value=audit), contextlib.redirect_stderr(stderr):
            exit_code = env_audit.main(["--output", str(output)])
        self.assertEqual(exit_code, 2)
        self.assertFalse(output.exists())
        self.assertIn("SCHEMA ERROR", stderr.getvalue())

    def test_reports_an_unwritable_output_location(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(env_audit, "collect_environment_audit", return_value=make_audit()), contextlib.redirect_stdout(
            io.StringIO()
        ), contextlib.redirect_stderr(stderr):
            exit_code = env_audit.main(["--output", str(self.root)])
        self.assertEqual(exit_code, 2)
        self.assertIn("could not be written", stderr.getvalue())

    def test_summary_fits_on_one_screen_and_names_the_automation_mode(self) -> None:
        summary = env_audit.render_summary(make_audit(), [], Path("audit.json"))
        self.assertLessEqual(len(summary.splitlines()), 30)
        self.assertIn("GUI_RELAY", summary)
        self.assertIn("NVIDIA GeForce RTX 3050 6GB Laptop GPU", summary)
        self.assertIn("all 4 critical checks PASS", summary)


if __name__ == "__main__":
    unittest.main()
