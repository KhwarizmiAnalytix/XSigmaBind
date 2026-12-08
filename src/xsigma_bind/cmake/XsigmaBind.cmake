# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

# xsigma_add_bindings(<target>
#     PREFIX        <macro prefix>          # DATETIME (reads DATETIME_EXPOSE, ...)
#     [NAMESPACE    <C++ namespace>]        # datetime
#     [PACKAGE      <python import name>]   # khwarizmi.datetime (default: lower-case target)
#     [MODULE       <module name>]          # DateTime (default: <target>)
#     [EXCEL_PREFIX <prefix>]               # DT
#     [VERSION      <library version>]      # default: PROJECT_VERSION
#     [LANGUAGES    <lang>...]              # python (capi, csharp, java, excel: planned)
#     [INCLUDE_DIR  <dir>...]               # default: ${CMAKE_CURRENT_SOURCE_DIR}/include
#     [HEADERS      <header>...]            # default: every header under INCLUDE_DIR
#     [IMPORTS      <api.json>...]          # dependencies' api.json (types reused, not rebound)
#     [EXTENSIONS_DIR <dir>]                # default: bindings/extensions if it exists
#     [TEMPLATES_DIR  <dir>]                # default: bindings/templates if it exists
#     [OUTPUT_DIR   <dir>])                 # default: ${CMAKE_CURRENT_BINARY_DIR}/xsigma_bind
#
# Generation is a custom command that depends on the public headers, the extension
# files and the generator itself; everything goes to the build tree. For Python the
# result is <OUTPUT_DIR>/python/<package path>/ holding __init__.py and the extension
# module, importable with PYTHONPATH=<OUTPUT_DIR>/python.
#
# Targets: <target>_bindings_model (api.json), <target>_python (the pybind11 module).
# Variables: <target>_API_JSON, <target>_PYTHON_DIR.

include_guard(GLOBAL)

set(_XSIGMA_BIND_CMAKE_DIR "${CMAKE_CURRENT_LIST_DIR}")
get_filename_component(_XSIGMA_BIND_PACKAGE_DIR "${CMAKE_CURRENT_LIST_DIR}" DIRECTORY)
get_filename_component(_XSIGMA_BIND_SITE_DIR "${_XSIGMA_BIND_PACKAGE_DIR}" DIRECTORY)

set(XSIGMA_BIND_LIBCLANG "$ENV{XSIGMA_BIND_LIBCLANG}" CACHE FILEPATH
    "libclang used by XsigmaBind (empty: auto-detect, see xsigma-bind info)")

function(_xsigma_bind_command out_var)
  if(NOT Python3_EXECUTABLE)
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
  endif()
  # PYTHONPATH points at the site-packages this file was installed into, so the
  # matching generator (and its pinned dependencies) is used.
  set(_cmd "${CMAKE_COMMAND}" -E env "PYTHONPATH=${_XSIGMA_BIND_SITE_DIR}")
  if(XSIGMA_BIND_LIBCLANG)
    list(APPEND _cmd "XSIGMA_BIND_LIBCLANG=${XSIGMA_BIND_LIBCLANG}")
  endif()
  list(APPEND _cmd "${Python3_EXECUTABLE}" -m xsigma_bind)
  set(${out_var} "${_cmd}" PARENT_SCOPE)
endfunction()

function(xsigma_add_bindings target)
  set(_one PREFIX NAMESPACE PACKAGE MODULE EXCEL_PREFIX VERSION EXTENSIONS_DIR TEMPLATES_DIR
           OUTPUT_DIR)
  set(_multi LANGUAGES INCLUDE_DIR HEADERS IMPORTS)
  cmake_parse_arguments(XSB "" "${_one}" "${_multi}" ${ARGN})
  if(NOT TARGET ${target})
    message(FATAL_ERROR "xsigma_add_bindings: ${target} is not a target")
  endif()
  if(NOT XSB_PREFIX)
    message(FATAL_ERROR "xsigma_add_bindings(${target}): PREFIX is required")
  endif()
  if(NOT XSB_MODULE)
    set(XSB_MODULE "${target}")
  endif()
  string(TOLOWER "${XSB_MODULE}" _module_lower)
  string(MAKE_C_IDENTIFIER "${_module_lower}" _module_id)
  if(NOT XSB_PACKAGE)
    set(XSB_PACKAGE "${_module_id}")
  endif()
  if(NOT XSB_LANGUAGES)
    set(XSB_LANGUAGES python)
  endif()
  if(NOT XSB_INCLUDE_DIR)
    set(XSB_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/include")
  endif()
  if(NOT XSB_VERSION AND PROJECT_VERSION)
    set(XSB_VERSION "${PROJECT_VERSION}")
  endif()
  if(NOT XSB_EXTENSIONS_DIR AND IS_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bindings/extensions")
    set(XSB_EXTENSIONS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/bindings/extensions")
  endif()
  if(NOT XSB_TEMPLATES_DIR AND IS_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/bindings/templates")
    set(XSB_TEMPLATES_DIR "${CMAKE_CURRENT_SOURCE_DIR}/bindings/templates")
  endif()
  if(NOT XSB_OUTPUT_DIR)
    set(XSB_OUTPUT_DIR "${CMAKE_CURRENT_BINARY_DIR}/xsigma_bind")
  endif()

  set(_headers)
  if(XSB_HEADERS)
    foreach(_h IN LISTS XSB_HEADERS)
      if(NOT IS_ABSOLUTE "${_h}")
        list(GET XSB_INCLUDE_DIR 0 _first)
        set(_h "${_first}/${_h}")
      endif()
      list(APPEND _headers "${_h}")
    endforeach()
  else()
    foreach(_dir IN LISTS XSB_INCLUDE_DIR)
      file(GLOB_RECURSE _found CONFIGURE_DEPENDS "${_dir}/*.h" "${_dir}/*.hpp" "${_dir}/*.hh"
           "${_dir}/*.hxx")
      list(APPEND _headers ${_found})
    endforeach()
  endif()
  list(SORT _headers)

  _xsigma_bind_command(_xsb)
  file(GLOB_RECURSE _generator_sources CONFIGURE_DEPENDS
       "${_XSIGMA_BIND_PACKAGE_DIR}/*.py" "${_XSIGMA_BIND_PACKAGE_DIR}/*.j2")

  set(_include_args)
  foreach(_dir IN LISTS XSB_INCLUDE_DIR)
    list(APPEND _include_args --include-dir "${_dir}")
  endforeach()
  set(_import_args)
  foreach(_imp IN LISTS XSB_IMPORTS)
    list(APPEND _import_args --import "${_imp}")
  endforeach()

  # Same include paths and defines as the real build, for every generator (Ninja,
  # Makefiles, Xcode, Visual Studio). Transitive usage requirements are included.
  set(_flags "${XSB_OUTPUT_DIR}/flags-$<CONFIG>.rsp")
  set(_inc "$<TARGET_PROPERTY:${target},INCLUDE_DIRECTORIES>")
  set(_def "$<TARGET_PROPERTY:${target},COMPILE_DEFINITIONS>")
  file(GENERATE OUTPUT "${_flags}" CONTENT
       "$<$<BOOL:${_inc}>:-I$<JOIN:${_inc},\n-I>\n>$<$<BOOL:${_def}>:-D$<JOIN:${_def},\n-D>\n>")
  get_target_property(_std ${target} CXX_STANDARD)
  if(NOT _std)
    set(_std 20)
  endif()

  set(_api_json "${XSB_OUTPUT_DIR}/api.json")
  string(REPLACE ";" "," _langs_csv "${XSB_LANGUAGES}")
  add_custom_command(
    OUTPUT "${_api_json}"
    # "--opt=value" keeps empty values (VERBATIM drops empty separate arguments).
    COMMAND ${_xsb} parse "--module=${XSB_MODULE}" "--prefix=${XSB_PREFIX}"
            "--namespace=${XSB_NAMESPACE}" "--package=${XSB_PACKAGE}"
            "--excel-prefix=${XSB_EXCEL_PREFIX}" "--version=${XSB_VERSION}"
            ${_include_args} --headers ${_headers} "--flags-file=${_flags}"
            "--std=c++${_std}" ${_import_args} "--languages=${_langs_csv}"
            "--out=${_api_json}"
    DEPENDS ${_headers} ${_generator_sources} ${XSB_IMPORTS} "${_flags}"
    COMMENT "XsigmaBind: parsing ${XSB_MODULE} headers"
    VERBATIM COMMAND_EXPAND_LISTS)
  add_custom_target(${target}_bindings_model DEPENDS "${_api_json}")
  set(${target}_API_JSON "${_api_json}" PARENT_SCOPE)

  foreach(_lang IN LISTS XSB_LANGUAGES)
    if(_lang STREQUAL "python")
      _xsigma_bind_python(${target})
      set(${target}_PYTHON_DIR "${XSB_OUTPUT_DIR}/python" PARENT_SCOPE)
    elseif(_lang MATCHES "^(capi|csharp|java|excel)$")
      message(FATAL_ERROR "xsigma_add_bindings(${target}): the ${_lang} backend is not "
                          "implemented yet; use LANGUAGES python")
    else()
      message(FATAL_ERROR "xsigma_add_bindings(${target}): unknown language '${_lang}'")
    endif()
  endforeach()

  message("  Bindings module     : ${XSB_MODULE} -> ${XSB_PACKAGE}")
  message("  Binding languages   : ${XSB_LANGUAGES}")
endfunction()

# Python backend: generated sources -> pybind11 module in <OUTPUT_DIR>/python/<package>.
macro(_xsigma_bind_python target)
  if(NOT TARGET pybind11::module)
    if(NOT pybind11_DIR)
      execute_process(COMMAND "${Python3_EXECUTABLE}" -m pybind11 --cmakedir
                      OUTPUT_VARIABLE _pybind11_dir OUTPUT_STRIP_TRAILING_WHITESPACE
                      RESULT_VARIABLE _pybind11_rc ERROR_QUIET)
      if(_pybind11_rc EQUAL 0)
        set(pybind11_DIR "${_pybind11_dir}")
      endif()
    endif()
    find_package(Python3 REQUIRED COMPONENTS Interpreter Development.Module)
    set(PYBIND11_FINDPYTHON ON)
    find_package(pybind11 3.0 CONFIG REQUIRED)
  endif()

  set(_py_out "${XSB_OUTPUT_DIR}/py")
  set(_ext_args)
  if(XSB_EXTENSIONS_DIR)
    set(_ext_args --extensions "${XSB_EXTENSIONS_DIR}")
  endif()
  execute_process(
    COMMAND ${_xsb} outputs --lang python --module "${XSB_MODULE}" --package "${XSB_PACKAGE}"
            ${_include_args} --headers ${_headers} ${_ext_args}
    OUTPUT_VARIABLE _rel_outputs RESULT_VARIABLE _rc ERROR_VARIABLE _err
    OUTPUT_STRIP_TRAILING_WHITESPACE)
  if(NOT _rc EQUAL 0)
    message(FATAL_ERROR "XsigmaBind: listing outputs failed:\n${_err}")
  endif()
  string(REPLACE "\n" ";" _rel_outputs "${_rel_outputs}")
  set(_outputs)
  set(_sources)
  foreach(_rel IN LISTS _rel_outputs)
    list(APPEND _outputs "${_py_out}/${_rel}")
    if(_rel MATCHES "\\.cpp$")
      list(APPEND _sources "${_py_out}/${_rel}")
    endif()
  endforeach()
  set(_ext_files)
  set(_ext_cpp)
  if(XSB_EXTENSIONS_DIR)
    file(GLOB _ext_files CONFIGURE_DEPENDS "${XSB_EXTENSIONS_DIR}/python/*")
    file(GLOB _ext_cpp CONFIGURE_DEPENDS "${XSB_EXTENSIONS_DIR}/python/*.cpp")
  endif()
  set(_tmpl_args)
  if(XSB_TEMPLATES_DIR)
    set(_tmpl_args --templates "${XSB_TEMPLATES_DIR}")
  endif()
  add_custom_command(
    OUTPUT ${_outputs}
    COMMAND ${_xsb} generate --model "${_api_json}" --lang python --out "${_py_out}"
            ${_import_args} ${_ext_args} ${_tmpl_args}
    DEPENDS "${_api_json}" ${_ext_files} ${_generator_sources}
    COMMENT "XsigmaBind: generating Python bindings for ${XSB_MODULE}"
    VERBATIM COMMAND_EXPAND_LISTS)

  string(REPLACE "." "/" _pkg_path "${XSB_PACKAGE}")
  set(_pkg_dir "${XSB_OUTPUT_DIR}/python/${_pkg_path}")
  pybind11_add_module(${target}_python MODULE ${_sources} ${_ext_cpp})
  set_target_properties(${target}_python PROPERTIES
    OUTPUT_NAME "_${_module_id}"
    LIBRARY_OUTPUT_DIRECTORY "$<1:${_pkg_dir}>"
    CXX_VISIBILITY_PRESET hidden)
  target_compile_features(${target}_python PRIVATE cxx_std_${_std})
  target_include_directories(${target}_python PRIVATE "${_py_out}/cpp" ${XSB_INCLUDE_DIR})
  target_link_libraries(${target}_python PRIVATE ${target})
  # Copy the pure-Python package files next to the extension module.
  add_custom_command(TARGET ${target}_python POST_BUILD
    COMMAND "${CMAKE_COMMAND}" -E copy_directory "${_py_out}/python" "${XSB_OUTPUT_DIR}/python"
    VERBATIM)
endmacro()
