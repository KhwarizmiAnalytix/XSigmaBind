# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""``VALUE(kind)`` types: converted to a native type in every language (plan section 2.3).

A kind relies only on members the C++ class already has, so no converter code is
written by hand. New kinds (e.g. ``money``) are added by a plugin registered under the
``xsigma_bind.value_kinds`` entry-point group with an object of this shape.

Code snippets use ``{T}`` for the fully qualified C++ type; ``src`` is the
``pybind11::handle`` (load) or the C++ value (cast).
"""

from __future__ import annotations

from dataclasses import dataclass

from xsigma_bind.model.api import Class, Function, TypeRef

INTEGRAL = {"int", "long", "long long", "short", "unsigned int", "unsigned long",
            "unsigned long long", "unsigned short", "std::int32_t", "std::int64_t",
            "std::int16_t", "std::uint32_t", "std::uint64_t", "std::uint16_t"}
FLOATING = {"double", "float", "long double"}


def _required_params(fn: Function) -> list[TypeRef]:
    return [p.type for p in fn.params if p.default is None and not p.default_opaque]


def _is_int(t: TypeRef) -> bool:
    return t.category == "builtin" and t.base_cpp in INTEGRAL


def _is_float(t: TypeRef) -> bool:
    return t.category == "builtin" and t.base_cpp in FLOATING


def _is_text(t: TypeRef) -> bool:
    return t.category in ("string", "string_view")


def _accessor(cls: Class, name: str, ok: object) -> bool:
    check = ok if callable(ok) else (lambda _t: True)
    return any(m.name == name and m.kind == "method" and not _required_params(m)
               and check(m.returns) for m in cls.methods)


def has_invalid(cls: Class) -> bool:
    """``invalid()`` maps an invalid value to None / null / an empty cell."""
    return any(m.name == "invalid" and m.kind == "method" and not _required_params(m)
               and m.returns.base_cpp == "bool" for m in cls.methods)


@dataclass(frozen=True)
class PythonCaster:
    #: Type shown in signatures and stubs.
    type_hint: str
    #: Body of ``bool load(handle src, bool convert)`` after the None check.
    load: str
    #: Body of ``static handle cast(const T& src, ...)`` after the invalid check.
    cast: str
    #: Extra ``#include`` lines (angle brackets or quotes included).
    includes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValueKind:
    name: str
    description: str
    python: PythonCaster

    def missing(self, cls: Class) -> list[str]:
        """Members the kind needs that the class lacks (empty when usable)."""
        out: list[str] = []
        if not cls.default_constructible:
            out.append(f"{cls.name}() default constructor (used as the converter's storage)")
        out.extend(_KIND_CHECKS[self.name](cls) if self.name in _KIND_CHECKS else [])
        return out


def _check_ymd(cls: Class) -> list[str]:
    out = []
    if not any(len(_required_params(c)) == 3 and all(_is_int(t) for t in _required_params(c))
               for c in cls.constructors):
        out.append(f"{cls.name}(int year, int month, int day) constructor")
    for acc in ("year", "month", "day"):
        if not _accessor(cls, acc, _is_int):
            out.append(f"int {acc}() const")
    return out


def _check_string(cls: Class) -> list[str]:
    out = []
    if not any(m.name == "from_string" and m.kind == "static"
               and len(_required_params(m)) == 1 and _is_text(_required_params(m)[0])
               for m in cls.methods):
        out.append(f"static {cls.name} from_string(std::string_view or const std::string&)")
    if not _accessor(cls, "to_string", _is_text):
        out.append("std::string to_string() const")
    return out


def _check_real(cls: Class) -> list[str]:
    out = []
    if not any(len(_required_params(c)) == 1 and _is_float(_required_params(c)[0])
               for c in cls.constructors):
        out.append(f"{cls.name}(double) constructor")
    if not _accessor(cls, "value", _is_float):
        out.append("double value() const")
    return out


_KIND_CHECKS = {"ymd": _check_ymd, "string": _check_string, "real": _check_real}

YMD = ValueKind(
    name="ymd",
    description="calendar date: datetime.date / LocalDate / DateOnly / Excel serial",
    python=PythonCaster(
        type_hint="datetime.date",
        includes=("<datetime.h>",),
        load=(
            "if (!PyDateTimeAPI) { PyDateTime_IMPORT; }\n"
            "if (!PyDateTimeAPI || !PyDate_Check(src.ptr())) { PyErr_Clear(); return false; }\n"
            "value = {T}(PyDateTime_GET_YEAR(src.ptr()), PyDateTime_GET_MONTH(src.ptr()),\n"
            "            PyDateTime_GET_DAY(src.ptr()));\n"
            "return true;"),
        cast=(
            "if (!PyDateTimeAPI) { PyDateTime_IMPORT; }\n"
            "if (!PyDateTimeAPI) { return handle(); }\n"
            "return PyDate_FromDate(static_cast<int>(src.year()), static_cast<int>(src.month()),\n"
            "                       static_cast<int>(src.day()));"),
    ),
)

STRING = ValueKind(
    name="string",
    description="parsed from / printed to text: str / String / string / Excel text",
    python=PythonCaster(
        type_hint="str",
        load=(
            "if (!isinstance<str>(src)) { return false; }\n"
            "value = {T}::from_string(src.cast<std::string>());\n"
            "return true;"),
        cast="return str(src.to_string()).release();",
    ),
)

REAL = ValueKind(
    name="real",
    description="wrapped floating-point number: float / double / double / Excel number",
    python=PythonCaster(
        type_hint="float",
        load=(
            "if (!PyFloat_Check(src.ptr()) && !(convert && PyLong_Check(src.ptr()))) { return false; }\n"
            "const double raw = PyFloat_AsDouble(src.ptr());\n"
            "if (raw == -1.0 && PyErr_Occurred()) { PyErr_Clear(); return false; }\n"
            "value = {T}(raw);\n"
            "return true;"),
        cast="return PyFloat_FromDouble(static_cast<double>(src.value()));",
    ),
)

BUILTIN_KINDS = {k.name: k for k in (YMD, STRING, REAL)}
