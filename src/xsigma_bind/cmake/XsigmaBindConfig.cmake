# XsigmaBind CMake package.
#
#   find_package(XsigmaBind REQUIRED)       # XsigmaBind_DIR = $(xsigma-bind cmake-dir)
#   xsigma_add_bindings(DateTime PREFIX DATETIME NAMESPACE datetime ...)
#
# The package lives inside the installed Python distribution, so the generator that
# CMake runs is always the one this file came from.

include("${CMAKE_CURRENT_LIST_DIR}/XsigmaBind.cmake")
set(XsigmaBind_FOUND TRUE)
