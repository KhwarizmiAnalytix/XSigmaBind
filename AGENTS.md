# XsigmaBind engineering guidance

XsigmaBind generates language bindings from annotated C++ headers. The design is in the
KhwarizmiAnalytix bindings plan (`KX_BIND_PLAN.md`, outside this repository). The
status and deviations are in `README.md` and `docs/decisions/`.

- Backends read only the API model (`model/api.py`, `api.json`), never the Clang AST.
  When a backend needs something new, add it to the model and the JSON Schema
  (`model/schema/api.schema.json`) together.
- Nothing is per class: never special-case a library type in a backend. Add a value kind,
  type mapper or annotation instead.
- Generated output must be deterministic. Update golden files with
  `XSIGMA_BIND_UPDATE_GOLDEN=1 python -m pytest` and review the diff.
- New validation rules need a fixture in `tests/fixtures/invalid/` and a test that checks
  the message (`file:line`, the problem and the fix).
- Fixture C++ follows the fleet rules: enums use `int` and `UPPER_SNAKE_CASE`
  enumerators; data members end with `_`.
- CMake summary messages align the colon at character 24 and print `ENABLE_*` options.
- Before reporting: `python -m pytest`, `python -m mypy --config-file mypy-strict.ini`,
  `ruff check src tests`. Report which commands ran and anything skipped (the e2e test
  skips without CMake/Ninja/pybind11).
