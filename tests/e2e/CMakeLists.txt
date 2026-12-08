# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

# End-to-end check: build the demo fixture library and its generated Python module.
#   cmake -S tests/e2e -B build-e2e -G Ninja -DXsigmaBind_DIR=$(xsigma-bind cmake-dir) \
#         -DPython3_EXECUTABLE=$(which python)
cmake_minimum_required(VERSION 3.20)
project(XsigmaBindDemo VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(DEMO_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../fixtures/demo")

add_library(demo STATIC "${DEMO_DIR}/src/demo.cpp")
target_include_directories(demo PUBLIC "${DEMO_DIR}/include")
set_target_properties(demo PROPERTIES POSITION_INDEPENDENT_CODE ON CXX_STANDARD 20)

find_package(XsigmaBind REQUIRED)
xsigma_add_bindings(demo
  PREFIX         DEMO
  NAMESPACE      demo
  MODULE         Demo
  PACKAGE        xsb_demo
  INCLUDE_DIR    "${DEMO_DIR}/include"
  EXTENSIONS_DIR "${DEMO_DIR}/bindings/extensions")

message("  Demo Python dir     : ${demo_PYTHON_DIR}")
