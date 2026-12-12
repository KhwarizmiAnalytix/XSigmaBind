# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""Build the demo fixture with CMake and run the generated module (plan section 9.6)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT, libclang_problem

pytestmark = pytest.mark.e2e


def _tool(name: str) -> str | None:
    return shutil.which(name) or next(
        (p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}") if Path(p).exists()),
        None)


def java_home() -> Path | None:
    """A JDK 21 or later: JAVA_HOME, Homebrew's, or the one of the `javac` on PATH."""
    found = [os.environ.get("JAVA_HOME"),
             *sorted(map(str, Path("/opt/homebrew/opt").glob("openjdk*/libexec/*/Contents/Home")))]
    javac = shutil.which("javac")
    if javac and Path(javac).resolve().parent != Path("/usr/bin"):  # macOS: a stub
        found.append(str(Path(javac).resolve().parents[1]))
    for home in (Path(h) for h in found if h):
        release = home / "release"
        if release.is_file():
            m = re.search(r'JAVA_VERSION="(\d+)', release.read_text(encoding="utf-8"))
            if m and int(m.group(1)) >= 21:
                return home
    return None


def run_cmake(source: Path, build: Path, generator: str, configs: tuple[str, ...] = ("",),
              *options: str) -> None:
    cmake, ninja = _tool("cmake"), _tool("ninja")
    if not cmake or not ninja:
        pytest.skip("CMake and Ninja are needed")
    if libclang_problem():
        pytest.skip(libclang_problem())
    try:
        import pybind11  # noqa: F401
    except ImportError:
        pytest.skip("pybind11 is not installed")
    cmake_dir = ROOT / "src" / "xsigma_bind" / "cmake"
    env = {**os.environ, "JAVA_HOME": str(java_home() or "")}
    proc = subprocess.run(
        [cmake, "-S", str(source), "-B", str(build), "-G", generator,
         f"-DCMAKE_MAKE_PROGRAM={ninja}", f"-DXsigmaBind_DIR={cmake_dir}",
         f"-DPython3_EXECUTABLE={sys.executable}", *options], capture_output=True, text=True,
        env=env, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for config in configs:
        args = ["--config", config] if config else []
        proc = subprocess.run([cmake, "--build", str(build), *args], capture_output=True,
                              text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    build = tmp_path_factory.mktemp("e2e")
    run_cmake(ROOT / "tests" / "e2e", build, "Ninja", ("",),
              f"-DDEMO_JAVA={'ON' if java_home() else 'OFF'}")
    return build


def _run(build: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(build / "xsigma_bind" / "python")}
    return subprocess.run([sys.executable, str(ROOT / "tests" / "e2e" / "check_demo.py"), *args],
                          env=env, capture_output=True, text=True, timeout=120, check=False)


def test_generated_module_behaves(built: Path) -> None:
    proc = _run(built)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_clean_shutdown_with_registered_script_object(built: Path) -> None:
    proc = _run(built, "shutdown")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _library(directory: Path) -> str:
    return next(str(p) for p in directory.iterdir() if p.suffix in (".dylib", ".so", ".dll"))


def test_c_abi_behaves(built: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "e2e" / "check_capi.py"),
         _library(built / "xsigma_bind" / "capi"), _library(built / "second" / "capi")],
        capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_excel_add_in_behaves(built: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "e2e" / "check_excel.py"),
         str(built / "xsigma_bind" / "excel" / "demo.xll"),
         str(built / "second" / "excel" / "second.xll")],
        capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("mode", [(), ("shutdown",)])
def test_java_behaves(built: Path, tmp_path: Path, mode: tuple[str, ...]) -> None:
    home = java_home()
    if home is None:
        pytest.skip("a JDK 21 or later is needed (JAVA_HOME)")
    preview = '"21' in (home / "release").read_text(encoding="utf-8")
    jars = [str(built / "xsigma_bind" / "java" / "demo.jar"),
            str(built / "second" / "java" / "second.jar")]
    flags = ["--release", "21", "--enable-preview"] if preview else []
    proc = subprocess.run(
        [str(home / "bin" / "javac"), *flags, "-cp", os.pathsep.join(jars), "-d", str(tmp_path),
         str(ROOT / "tests" / "e2e" / "CheckJava.java")], capture_output=True, text=True,
        check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    proc = subprocess.run(
        [str(home / "bin" / "java"), *(["--enable-preview"] if preview else []),
         "--enable-native-access=ALL-UNNAMED", "-cp", os.pathsep.join([*jars, str(tmp_path)]),
         "CheckJava", *mode], capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_packed_types_round_trip(built: Path) -> None:
    proc = subprocess.run([str(built / "capi_codec")], capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_python_module_uses_another_modules_classes(built: Path) -> None:
    code = ("import xsb_demo as d, xsb_second as s; h = s.Holder(); h.keep(d.Circle(2.0)); "
            "assert type(h.kept()) is d.Circle and isinstance(s.UnitSquare(), d.Shape)")
    path = os.pathsep.join(str(built / x / "python") for x in ("xsigma_bind", "second"))
    proc = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": path},
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_interface_library_with_two_configurations(tmp_path: Path) -> None:
    """Include paths of an INTERFACE target, an unannotated header that cannot compile,
    and Debug and Release modules side by side."""
    run_cmake(ROOT / "tests" / "e2e" / "header_only", tmp_path, "Ninja Multi-Config",
           ("Debug", "Release"))
    code = "import xsb_hdr; t = xsb_hdr.Thing(); print(t.answer(), t.debug())"
    for config, expected in (("Debug", "42 True"), ("Release", "42 False")):
        env = {**os.environ, "PYTHONPATH": str(tmp_path / "xsigma_bind" / "python" / config)}
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                              text=True, timeout=120, check=False)
        assert proc.stdout.strip() == expected, proc.stdout + proc.stderr
