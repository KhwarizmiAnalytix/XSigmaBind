# Decisions

Status of the open decisions in `KX_BIND_PLAN.md` §11. Each settled decision gets its
own short record here (context, options, decision, consequences).

| # | Question | Status in this repository |
|---|---|---|
| 1 | Java: JDK 22+ (Panama FFM)? | Open; Java backend not started |
| 2 | Excel: native XLL or Excel-DNA? | Open; Excel backend not started |
| 3 | Python: pybind11 3.x or nanobind? | Implemented with pybind11 3.x, as recommended (multiple inheritance, `smart_holder`, embedding) |
| 4 | C#: .NET Framework 4.x support? | Open |
| 5 | License header for generated code | Open; generated files carry only a "generated, do not edit" line |
| 6 | Commit `api.json` for API review? | Supported: `xsigma-bind parse … --check` fails when the committed file is stale |
| 7 | DateTime `day_count` interface and `unregister_*` on registries | Open (DateTime change, plan phase 3) |
| 8 | Python embedded in the Excel XLL? | Open |
| 9 | C++ worker threads calling script implementations | Allowed: members marked `THREADSAFE` release the GIL so worker threads can call overrides without deadlock |

## Deviations from the plan, made while building

- **Name.** The tool is XsigmaBind. Annotation strings are `xsigma:*`, the parse define
  is `__XSIGMA_WRAP__`, and the CMake function is `xsigma_add_bindings()`.
- **libclang.** The newest system LLVM is used before the pinned wheel, because
  libclang 18 (the latest wheel) cannot parse current Xcode libc++ headers.
- **CMake package location.** The CMake files ship inside the Python package
  (`src/xsigma_bind/cmake/`, printed by `xsigma-bind cmake-dir`) rather than a top-level
  `cmake/`, so the CMake code always matches the installed generator.
- **`THREADSAFE`** also controls GIL release in Python (decision 9 above).
