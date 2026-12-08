# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""Build the demo fixture with CMake and run the generated module (plan section 9.6)."""

from __future__ import annotations

import os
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


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    cmake, ninja = _tool("cmake"), _tool("ninja")
    if not cmake or not ninja:
        pytest.skip("CMake and Ninja are needed")
    if libclang_problem():
        pytest.skip(libclang_problem())
    try:
        import pybind11  # noqa: F401
    except ImportError:
        pytest.skip("pybind11 is not installed")
    build = tmp_path_factory.mktemp("e2e")
    cmake_dir = ROOT / "src" / "xsigma_bind" / "cmake"
    subprocess.run([cmake, "-S", str(ROOT / "tests" / "e2e"), "-B", str(build), "-G", "Ninja",
                    f"-DCMAKE_MAKE_PROGRAM={ninja}", f"-DXsigmaBind_DIR={cmake_dir}",
                    f"-DPython3_EXECUTABLE={sys.executable}"], check=True, capture_output=True)
    proc = subprocess.run([cmake, "--build", str(build)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return build / "xsigma_bind" / "python"


def _run(pkg: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(pkg)}
    return subprocess.run([sys.executable, str(ROOT / "tests" / "e2e" / "check_demo.py"), *args],
                          env=env, capture_output=True, text=True, timeout=120)


def test_generated_module_behaves(built: Path) -> None:
    proc = _run(built)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_clean_shutdown_with_registered_script_object(built: Path) -> None:
    proc = _run(built, "shutdown")
    assert proc.returncode == 0, proc.stdout + proc.stderr
