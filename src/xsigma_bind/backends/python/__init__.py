# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""pybind11 3.x backend (plan section 5.2, phase 5).

Output layout (relative to the output directory)::

    cpp/xsigma_bind_casters.h     VALUE-type converters, included by every source
    cpp/<header id>.cpp           one per public header, so they compile in parallel
                                  (a comment only, if it has nothing to register)
    cpp/module.cpp                PYBIND11_MODULE; registers everything in dependency order
    python/<package>/__init__.py  re-exports the extension, registry clean-up, extensions

Registration runs in phases so cross-header references always resolve: top-level
enums, then every class object (bases before derived, nested enums with their class),
then every class's members, then free functions. Default arguments are therefore only
evaluated once every type they mention is registered.
"""

from __future__ import annotations

import keyword
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import jinja2

from xsigma_bind import __version__, plugins
from xsigma_bind.backends import GeneratedFile, GenerateOptions, OutputSpec
from xsigma_bind.diagnostics import BindError, Diagnostic, Severity
from xsigma_bind.model import naming
from xsigma_bind.model.api import Class, Enum, Function, Module, TypeIndex, TypeRef
from xsigma_bind.model.docs import docstring
from xsigma_bind.model.lowering import arities, ordered_classes, selected, virtuals
from xsigma_bind.model.registry import registrations
from xsigma_bind.model.value_kinds import has_invalid

TEMPLATES = Path(__file__).parent / "templates"

_BINARY = {"==": "__eq__", "!=": "__ne__", "<": "__lt__", "<=": "__le__", ">": "__gt__",
           ">=": "__ge__", "+": "__add__", "-": "__sub__", "*": "__mul__", "/": "__truediv__",
           "%": "__mod__", "+=": "__iadd__", "-=": "__isub__", "*=": "__imul__",
           "/=": "__itruediv__", "[]": "__getitem__"}
_UNARY = {"-": "__neg__", "+": "__pos__", "~": "__invert__"}


def extension_name(module: Module | str) -> str:
    name = module if isinstance(module, str) else module.name
    return "_" + naming.identifier(name).lower()


def package_name(module: Module) -> str:
    return module.package or module.name.lower()


def _for_python(only: list[str]) -> bool:
    return selected(only, "python")


def _has_opaque(fn: Function) -> bool:
    return any(p.default_opaque for p in fn.params)


def _cstr(text: str) -> str:
    """C++ raw string literal (docstrings may contain quotes and backslashes)."""
    if not text:
        return '""'
    return f'R"xsbdoc({text})xsbdoc"'


def _pyarg(name: str) -> str:
    return name + "_" if keyword.iskeyword(name) else name


@dataclass(frozen=True)
class _Caster:
    """pybind11 conversion of one wire type (``model.value_kinds.WIRES``)."""

    #: Type shown in signatures.
    type_hint: str
    #: Body of ``bool load(handle src, bool convert)``; sets ``v``, then uses ``{value}``.
    load: str
    #: Body of ``static handle cast(const T& src, ...)``; ``{wire}`` is the wire value.
    cast: str
    includes: tuple[str, ...] = ()
    #: Type shown for arguments, when more is accepted than is returned.
    argument_hint: str = ""


_CASTERS = {
    "date": _Caster(
        type_hint="datetime.date",
        argument_hint="datetime.date | float",
        includes=("<datetime.h>", "<chrono>", "<cmath>"),
        load=(
            "if (!PyDateTimeAPI) { PyDateTime_IMPORT; }\n"
            "// A number is an Excel date, with the rules of the Excel backend: 1 is 1900-01-01,\n"
            "// and 60 (1900-02-29) never existed. Numeric overloads are tried first.\n"
            "if (!PyBool_Check(src.ptr()) && (PyFloat_Check(src.ptr()) || PyIndex_Check(src.ptr())))\n"
            "{\n"
            "    if (!convert) { return false; }\n"
            "    const double x = PyFloat_AsDouble(src.ptr());\n"
            "    if (x == -1.0 && PyErr_Occurred()) { throw error_already_set(); }\n"
            "    if (!(x >= 1 && x < 2958466) || x == 60 || x != std::floor(x))\n"
            "    {\n"
            "        throw value_error(str(src).cast<std::string>() +\n"
            "            \" is not an Excel date: expected a whole number from 1 (1900-01-01) to \"\n"
            "            \"2958465 (9999-12-31), except 60\");\n"
            "    }\n"
            "    const std::chrono::year_month_day d{\n"
            "        std::chrono::sys_days{std::chrono::year{1899} / 12 / 31} +\n"
            "        std::chrono::days{static_cast<int>(x) - (x > 60 ? 1 : 0)}};\n"
            "    const int v = static_cast<int>(d.year()) * 10000 +\n"
            "                  static_cast<int>(static_cast<unsigned>(d.month())) * 100 +\n"
            "                  static_cast<int>(static_cast<unsigned>(d.day()));\n"
            "    value = {value};\n"
            "    return true;\n"
            "}\n"
            "if (!PyDateTimeAPI || !PyDate_Check(src.ptr())) { PyErr_Clear(); return false; }\n"
            "// datetime.datetime is a datetime.date: refuse it, its time would be lost.\n"
            "if (PyDateTime_Check(src.ptr())) { return false; }\n"
            "const int v = PyDateTime_GET_YEAR(src.ptr()) * 10000 +\n"
            "              PyDateTime_GET_MONTH(src.ptr()) * 100 + PyDateTime_GET_DAY(src.ptr());\n"
            "value = {value};\n"
            "return true;"),
        cast=(
            "if (!PyDateTimeAPI) { PyDateTime_IMPORT; }\n"
            "if (!PyDateTimeAPI) { return handle(); }\n"
            "const int v = {wire};\n"
            "return PyDate_FromDate(v / 10000, v / 100 % 100, v % 100);")),
    "string": _Caster(
        type_hint="str",
        load=(
            "if (!isinstance<str>(src)) { return false; }\n"
            "const std::string v = src.cast<std::string>();\n"
            "value = {value};\n"
            "return true;"),
        cast="return str({wire}).release();"),
    "double": _Caster(
        type_hint="float",
        load=(
            "if (!PyFloat_Check(src.ptr()) && !(convert && PyLong_Check(src.ptr()))) { return false; }\n"
            "const double v = PyFloat_AsDouble(src.ptr());\n"
            "if (v == -1.0 && PyErr_Occurred()) { PyErr_Clear(); return false; }\n"
            "value = {value};\n"
            "return true;"),
        cast="return PyFloat_FromDouble({wire});"),
}


# ---------------------------------------------------------------------- view model
@dataclass
class _ClassView:
    cls: Class
    py_name: str
    id: str
    scope: str
    holder_args: str
    trampoline: str = ""
    trampoline_code: str = ""
    nested_enums: list[str] = field(default_factory=list)
    members: list[str] = field(default_factory=list)
    extension_hook: str = ""
    doc: str = '""'


@dataclass
class _HeaderView:
    header: str
    id: str
    #: Headers declaring every type the bindings mention (a header may only
    #: forward-declare them, and pybind11 needs complete types).
    includes: list[str] = field(default_factory=list)
    enums: list[tuple[str, str]] = field(default_factory=list)  # (function name, body)
    classes: list[_ClassView] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        """Nothing to register: the source is a stub (it must exist, see ``outputs``)."""
        return not (self.enums or self.classes or self.functions)


class _Generator:
    def __init__(self, module: Module, index: TypeIndex, options: GenerateOptions) -> None:
        self.module = module
        self.index = index
        self.options = options
        self.diags: list[Diagnostic] = []
        self.py_names: dict[str, str] = {}
        self.scopes: dict[str, str] = {}
        for mod in [*index.imported, module]:
            for c in mod.classes:
                self.py_names[c.qualname] = naming.pascal(c.exposed_name)
            for e in mod.enums:
                self.py_names[e.qualname] = naming.pascal(e.exposed_name)

    # ------------------------------------------------------------- helpers
    def handle_class(self, t: TypeRef) -> Class | None:
        if t.category != "record":
            return None
        cls = self.index.classes.get(t.name)
        return cls if cls is not None and cls.kind == "handle" else None

    def scope_of(self, qualname: str) -> str:
        """C++ expression for the Python scope (module or enclosing class) of a type."""
        if qualname in self.scopes:
            return self.scopes[qualname]
        parent = qualname.rsplit("::", 1)[0] if "::" in qualname else ""
        if parent in self.index.classes and self.index.is_local(parent):
            expr = f'{self.scope_of(parent)}.attr("{self.py_names[parent]}")'
        else:
            expr = "m"
        self.scopes[qualname] = expr
        return expr

    def arg_list(self, fn: Function, count: int | None = None) -> list[str]:
        out = []
        params = fn.params if count is None else fn.params[:count]
        for p in params:
            text = f'py::arg("{_pyarg(p.name)}")'
            nullable = p.type.category == "shared_ptr" or p.type.ref == "pointer"
            if nullable and p.default in ("nullptr", "NULL", "0"):
                text += ".none(true)"
            if count is None and p.default is not None:
                text += f" = {p.default}"
            out.append(text)
        return out

    def policy(self, fn: Function, member: bool) -> str:
        t = fn.returns
        if t.ref in ("lvalue", "pointer") and self.handle_class(t) is not None:
            return ("py::return_value_policy::reference_internal" if member
                    else "py::return_value_policy::reference")
        return ""

    def fnptr(self, owner: str, fn: Function, free: bool = False) -> str:
        args = ", ".join(p.type.cpp for p in fn.params)
        target = fn.qualname if free else f"{fn.inherited_from or owner}::{fn.name}"
        if free or fn.kind == "static":
            return f"static_cast<{fn.returns.cpp} (*)({args})>(&{target})"
        cls_name = fn.inherited_from or owner
        const = " const" if fn.const else ""
        return f"static_cast<{fn.returns.cpp} ({cls_name}::*)({args}){const}>(&{target})"

    def lambda_call(self, owner: str, fn: Function, count: int) -> str:
        """A lambda taking the first ``count`` parameters, so C++ applies the rest of
        the defaults (used when a default cannot be written in generated code)."""
        params = fn.params[:count]
        decl = ", ".join(f"{p.type.cpp} xsb_a{i}" for i, p in enumerate(params))
        fwd = ", ".join(f"std::forward<{p.type.cpp}>(xsb_a{i})" for i, p in enumerate(params))
        if fn.kind == "function":
            return f"[]({decl}) -> decltype(auto) {{ return {fn.qualname}({fwd}); }}"
        if fn.kind == "static":
            return f"[]({decl}) -> decltype(auto) {{ return {owner}::{fn.name}({fwd}); }}"
        self_t = f"const {owner}&" if fn.const else f"{owner}&"
        sep = ", " if decl else ""
        return (f"[]({self_t} xsb_self{sep}{decl}) -> decltype(auto) "
                f"{{ return xsb_self.{fn.name}({fwd}); }}")

    def def_lines(self, method: str, name: str, owner: str, fn: Function,
                  extra: tuple[str, ...] = (), free: bool = False) -> list[str]:
        doc = _cstr(docstring(fn.doc))
        policy = self.policy(fn, member=not free and fn.kind != "static")
        tail = [*extra, *([policy] if policy else [])]
        if fn.threadsafe:
            # THREADSAFE members run without the GIL, so C++ worker threads they start
            # can call script overrides (which take the GIL) without deadlocking.
            tail.append("py::call_guard<py::gil_scoped_release>()")
        if not _has_opaque(fn):
            parts = [f'"{name}"', self.fnptr(owner, fn, free), *self.arg_list(fn), *tail, doc]
            return [f"{method}({', '.join(parts)});"]
        lines = []
        for n in arities(fn):
            parts = [f'"{name}"', self.lambda_call(owner, fn, n), *self.arg_list(fn, n), *tail, doc]
            lines.append(f"{method}({', '.join(parts)});")
        return lines

    # ------------------------------------------------------------- enums
    def enum_code(self, enum: Enum, scope: str) -> str:
        py = naming.pascal(enum.exposed_name)
        lines = [(f'py::native_enum<{enum.qualname}>({scope}, "{py}", "enum.Enum", '
                 f'{_cstr(docstring(enum.doc))})')]
        for v in enum.values:
            doc = f", {_cstr(v.doc)}" if v.doc else ""
            lines.append(f'    .value("{v.name}", {enum.qualname}::{v.name}{doc})')
        lines.append("    .finalize();")
        return "\n".join(lines)

    # ------------------------------------------------------------- classes
    def trampoline(self, cls: Class, tname: str) -> str:
        lines = [f"class {tname} : public {cls.qualname}, public py::trampoline_self_life_support",
                 "{", "public:", f"    using xsb_base = {cls.qualname};"]
        declared = False
        for ctor in cls.constructors:
            counts = arities(ctor) if _has_opaque(ctor) else [len(ctor.params)]
            for n in counts:
                params = ctor.params[:n]
                decl = ", ".join(f"{p.type.cpp} xsb_a{i}" for i, p in enumerate(params))
                fwd = ", ".join(f"std::forward<{p.type.cpp}>(xsb_a{i})"
                                for i, p in enumerate(params))
                explicit = "explicit " if n == 1 else ""
                lines.append(f"    {explicit}{tname}({decl}) : xsb_base({fwd}) {{}}")
                declared = True
        if not declared:
            lines.append(f"    {tname}() = default;")
        for i, (m, _owner) in enumerate(virtuals(cls, self.index)):
            decl = ", ".join(f"{p.type.cpp} xsb_a{j}" for j, p in enumerate(m.params))
            args = ", ".join(f"xsb_a{j}" for j in range(len(m.params)))
            const = " const" if m.const else ""
            noexcept = " noexcept" if m.noexcept else ""
            macro = "PYBIND11_OVERRIDE_PURE_NAME" if m.pure else "PYBIND11_OVERRIDE_NAME"
            call = f'{macro}(xsb_ret_{i}, xsb_base, "{m.exposed_name}", {m.name}, {args});'
            lines.append(f"    using xsb_ret_{i} = {m.returns.cpp};")
            lines.append(f"    {m.returns.cpp} {m.name}({decl}){const}{noexcept} override")
            lines.append("    {")
            if m.noexcept:
                # An exception cannot leave a noexcept method: report it, then terminate
                # exactly as C++ would, instead of returning a made-up value.
                lines.append(f"        try {{ {call} }}")
                lines.append("        catch (py::error_already_set& e) {")
                lines.append("            py::gil_scoped_acquire xsb_gil;")
                lines.append(f'            e.discard_as_unraisable("{cls.qualname}::{m.name}");')
                lines.append("        }")
                lines.append("        std::terminate();")
            else:
                lines.append(f"        {call}")
            lines.append("    }")
        lines.append("};")
        return "\n".join(lines)

    def class_view(self, cls: Class) -> _ClassView:
        cid = naming.identifier(cls.qualname)
        py = self.py_names[cls.qualname]
        tname = f"xsb_trampoline_{cid}" if cls.extensible else ""
        bases = [b for b in cls.effective_bases if b in self.index.classes]
        holder = ", ".join([cls.qualname, *([tname] if tname else []), *bases, "py::smart_holder"])
        view = _ClassView(cls=cls, py_name=py, id=cid, scope=self.scope_of(cls.qualname),
                          holder_args=holder, trampoline=tname,
                          doc=_cstr(docstring(cls.doc)))
        if tname:
            view.trampoline_code = self.trampoline(cls, tname)
        for eq in cls.enums:
            enum = self.index.enums[eq]
            if _for_python(enum.only):
                view.nested_enums.append(self.enum_code(enum, "cls"))
        view.members = self.members(cls, view)
        return view

    def from_string_constructor(self, cls: Class) -> list[str]:
        """A class whose ``from_string`` makes an object of that class is also constructed
        from the text: ``DayCountFraction("ACT/360")``."""
        q = cls.qualname
        out = []
        for m in cls.methods:
            t = m.returns
            shared = t.category == "shared_ptr" and not t.ref and t.args[0].name == q
            if m.name != "from_string" or m.kind != "static" or not _for_python(m.only) \
                    or _has_opaque(m) or not (shared or (t.category == "record" and t.name == q)) \
                    or not m.params or m.params[0].type.category not in ("string", "string_view") \
                    or any(p.default is None for p in m.params[1:]):
                continue
            decl = ", ".join(f"{p.type.cpp} xsb_a{i}" for i, p in enumerate(m.params))
            fwd = ", ".join(f"std::forward<{p.type.cpp}>(xsb_a{i})"
                            for i, p in enumerate(m.params))
            make = f"{q}::from_string({fwd})"
            if shared:  # Python has no const objects
                make = f"std::const_pointer_cast<{q}>({make})"
            parts = [f"py::init([]({decl}) {{ return {make}; }})", *self.arg_list(m),
                     _cstr(docstring(m.doc))]
            out.append(f"cls.def({', '.join(parts)});")
        return out

    def members(self, cls: Class, view: _ClassView) -> list[str]:
        q = cls.qualname
        out: list[str] = []
        if not cls.abstract or cls.extensible:
            for ctor in cls.constructors:
                if not _for_python(ctor.only):
                    continue
                alias = view.trampoline and (cls.abstract or ctor.access == "protected")
                init = "py::init_alias" if alias else "py::init"
                counts = arities(ctor) if _has_opaque(ctor) else [len(ctor.params)]
                for n in counts:
                    types = ", ".join(p.type.cpp for p in ctor.params[:n])
                    args = self.arg_list(ctor, n if _has_opaque(ctor) else None)
                    parts = [f"{init}<{types}>()", *args, _cstr(docstring(ctor.doc))]
                    out.append(f"cls.def({', '.join(parts)});")
        out += self.from_string_constructor(cls)
        methods = [m for m in cls.methods if not m.override_only and _for_python(m.only)]
        names = {m.name for m in methods}
        setters = {m.name: m for m in methods if m.name.startswith("set_") and len(m.params) == 1}
        used_setters: set[str] = set()
        for m in methods:
            if m.kind == "operator":
                out += self.operator(cls, m)
                continue
            if m.property and m.kind == "method" and not m.params:
                setter = setters.get("set_" + m.name)
                getter = self.fnptr(q, m)
                if setter is not None:
                    used_setters.add(setter.name)
                    out.append(f'cls.def_property("{m.exposed_name}", {getter}, '
                               f"{self.fnptr(q, setter)}, {_cstr(docstring(m.doc))});")
                else:
                    out.append(f'cls.def_property_readonly("{m.exposed_name}", {getter}, '
                               f"{_cstr(docstring(m.doc))});")
                continue
        for m in methods:
            if m.kind == "operator" or (m.property and m.kind == "method" and not m.params) \
                    or m.name in used_setters:
                continue
            method = "cls.def_static" if m.kind == "static" else "cls.def"
            out += self.def_lines(method, m.exposed_name, q, m)
        if "operator<=>" in names:
            for op, dunder in (("<", "__lt__"), ("<=", "__le__"), (">", "__gt__"),
                               (">=", "__ge__")):
                if f"operator{op}" not in names:
                    out.append(f'cls.def("{dunder}", [](const {q}& a, const {q}& b) '
                               f"{{ return a {op} b; }}, py::is_operator());")
        for m in methods:
            if m.name == "to_string" and m.kind == "method" and not m.params \
                    and m.returns.category in ("string", "string_view"):
                out.append(f'cls.def("__str__", [](const {q}& self) '
                           "{ return std::string(self.to_string()); });")
                out.append(f'cls.def("__repr__", [](const {q}& self) '
                           f'{{ return "<{view.py_name} " + std::string(self.to_string()) + ">"; }});')
            if m.name == "hash" and m.kind == "method" and not m.params:
                out.append(f'cls.def("__hash__", [](const {q}& self) '
                           "{ return static_cast<py::ssize_t>(self.hash()); });")
        for f in cls.fields:
            if not _for_python(f.only):
                continue
            name = naming.strip_member_suffix(f.exposed_name)
            kind = ("def_readonly" if f.readonly else "def_readwrite") + \
                ("_static" if f.static else "")
            out.append(f'cls.{kind}("{name}", &{q}::{f.name}, {_cstr(docstring(f.doc))});')
        for fn in self.module.functions:
            if fn.name.startswith("operator") and fn.params and _for_python(fn.only):
                owner = self.handle_class(fn.params[0].type)
                if owner is not None and owner.qualname == q:
                    out += self.free_operator(cls, fn)
        return out

    def operator(self, cls: Class, m: Function) -> list[str]:
        sym = naming.operator_symbol(m.name) or ""
        if sym == "()":
            return self.def_lines("cls.def", "__call__", cls.qualname, m)
        if sym == "<=>":
            return []
        dunder = _UNARY.get(sym) if not m.params else _BINARY.get(sym)
        if dunder is None:
            return []
        return self.def_lines("cls.def", dunder, cls.qualname, m, ("py::is_operator()",))

    def free_operator(self, cls: Class, fn: Function) -> list[str]:
        sym = naming.operator_symbol(fn.name) or ""
        dunder = _UNARY.get(sym) if len(fn.params) == 1 else _BINARY.get(sym)
        if dunder is None:
            return []
        doc = _cstr(docstring(fn.doc))
        return [f'cls.def("{dunder}", {self.fnptr("", fn, free=True)}, py::is_operator(), {doc});']

    # ------------------------------------------------------------- module
    def registries(self) -> list[dict[str, str]]:
        out = []
        for cls in self.module.classes:
            if cls.kind != "handle" or not _for_python(cls.only):
                continue
            for r in registrations(cls):
                if r.unregister is not None:
                    out.append({"cls": self.py_names[cls.qualname],
                                "register": r.register.name,
                                "unregister": r.unregister.name,
                                "key": _pyarg(r.register.params[0].name)})
        return out

    def casters(self) -> tuple[list[str], list[str]]:
        kinds = plugins.value_kinds()
        includes: list[str] = []
        blocks: list[str] = []
        for mod in [*self.index.imported, self.module]:
            for cls in sorted(mod.classes, key=lambda c: c.qualname):
                if cls.kind != "value":
                    continue
                kind = kinds.get(cls.value_kind or "")
                if kind is None:
                    continue
                caster = _CASTERS[kind.wire]
                for inc in caster.includes:
                    if f"#include {inc}" not in includes:
                        includes.append(f"#include {inc}")
                inc = f'#include "{cls.header}"'
                if inc not in includes:
                    includes.append(inc)
                nullable = has_invalid(cls)
                none_hint = " | None" if nullable else ""
                hint = f'const_name("{caster.type_hint}{none_hint}")'
                if caster.argument_hint:
                    hint = (f'io_name("{caster.argument_hint}{none_hint}", '
                            f'"{caster.type_hint}{none_hint}")')
                t = cls.qualname
                load = caster.load.replace("{value}", kind.unpack(t, "v"))
                cast = caster.cast.replace("{wire}", kind.pack("src"))
                none_load = (f"if (src.is_none()) {{ value = {t}(); return true; }}\n"
                             if nullable else "")
                none_cast = "if (src.invalid()) { return none().release(); }\n" if nullable else ""
                blocks.append(_CASTER.format(
                    T=t, hint=hint,
                    load=_indent(none_load + load, 8), cast=_indent(none_cast + cast, 8)))
        return includes, blocks

    def run(self) -> list[GeneratedFile]:
        env = _environment(self.options.templates_dir)
        module = self.module
        ext = extension_name(module)
        headers = {h: _HeaderView(h, naming.header_id(h)) for h in module.headers}
        for enum in module.enums:
            if enum.parent is None and _for_python(enum.only) and enum.header in headers:
                hv = headers[enum.header]
                hv.enums.append((f"xsb_enum_{naming.identifier(enum.qualname)}",
                                 self.enum_code(enum, "m")))
        ordered = ordered_classes(module, "python")
        views = {c.qualname: self.class_view(c) for c in ordered}
        ext_hooks = self.extension_hooks()
        for view in views.values():
            view.extension_hook = ext_hooks.get(view.cls.name, "")
            if view.cls.header in headers:
                headers[view.cls.header].classes.append(view)
        for fn in module.functions:
            if not _for_python(fn.only) or fn.location.file not in headers:
                continue
            if fn.name.startswith("operator"):
                owner = self.handle_class(fn.params[0].type) if fn.params else None
                if owner is None or not self.index.is_local(owner.qualname):
                    self.diags.append(Diagnostic(
                        Severity.WARNING, f"{fn.qualname}: free operators are bound on the "
                        "class of their first parameter, which is not an exposed local class; "
                        "skipped for Python", fn.location.file, fn.location.line))
                continue
            headers[fn.location.file].functions += self.def_lines(
                "m.def", fn.exposed_name, "", fn, free=True)
        for hv in headers.values():
            hv.includes = self.includes_for(hv)
        includes, casters = self.casters()
        ctx: dict[str, Any] = {"version": __version__, "module": module, "ext": ext}
        files = [GeneratedFile("cpp/xsigma_bind_casters.h", env.get_template(
            "casters.h.j2").render(ctx, includes=includes, casters=casters))]
        for hv in headers.values():
            files.append(GeneratedFile(f"cpp/{hv.id}.cpp", env.get_template(
                "header.cpp.j2").render(ctx, h=hv)))
        top_enums = [name for hv in headers.values() for name, _ in hv.enums]
        files.append(GeneratedFile("cpp/module.cpp", env.get_template("module.cpp.j2").render(
            ctx, headers=[hv for hv in headers.values() if not hv.empty], top_enums=top_enums,
            classes=list(views.values()), imports=[package_name(m) for m in self.index.imported],
            doc=docstring(module_doc(module)))))
        pkg_dir = "python/" + package_name(module).replace(".", "/")
        py_ext = self.python_extensions()
        public = sorted({*(v.py_name for v in views.values() if v.scope == "m"),
                         *(naming.pascal(e.exposed_name) for e in module.enums
                           if e.parent is None and _for_python(e.only)),
                         *(f.exposed_name for f in module.functions
                           if _for_python(f.only) and not f.name.startswith("operator"))})
        files.append(GeneratedFile(f"{pkg_dir}/__init__.py", env.get_template(
            "__init__.py.j2").render(ctx, names=public, registries=self.registries(),
                                     extensions=py_ext,
                                     package=package_name(module))))
        for item in py_ext:
            files.append(GeneratedFile(f"{pkg_dir}/_extensions/{item['module']}.py",
                                       Path(item["path"]).read_text(encoding="utf-8")))
        if py_ext:
            files.append(GeneratedFile(f"{pkg_dir}/_extensions/__init__.py", ""))
        if any(d.severity is Severity.ERROR for d in self.diags):
            raise BindError(self.diags)
        return files

    def includes_for(self, hv: _HeaderView) -> list[str]:
        types: list[TypeRef] = []
        fns: list[Function] = []
        for view in hv.classes:
            fns += view.cls.all_functions()
            types += [f.type for f in view.cls.fields]
            for anc in view.cls.ancestors:
                base = self.index.classes.get(anc)
                if base is not None:
                    fns += base.methods  # trampolines override inherited virtuals
        fns += [f for f in self.module.functions if f.location.file == hv.header]
        for fn in fns:
            types += [fn.returns, *(p.type for p in fn.params)]
        found: set[str] = set()
        for t in types:
            for x in t.walk():
                decl = self.index.classes.get(x.name) or self.index.enums.get(x.name)
                if decl is not None and decl.header:
                    found.add(decl.header)
        for view in hv.classes:
            for b in view.cls.effective_bases:
                base = self.index.classes.get(b)
                if base is not None:
                    found.add(base.header)
        found.discard(hv.header)
        return sorted(found)

    # ------------------------------------------------------------- extensions
    def _ext_dir(self) -> Path | None:
        if self.options.extensions_dir is None:
            return None
        d = self.options.extensions_dir / "python"
        return d if d.is_dir() else None

    def extension_hooks(self) -> dict[str, str]:
        d = self._ext_dir()
        if d is None:
            return {}
        names = {c.name for c in self.module.classes if c.kind == "handle"}
        out = {}
        for f in sorted(d.glob("*.cpp")):
            if f.stem not in names:
                raise BindError([Diagnostic(Severity.ERROR, f"{f}: no exposed handle class "
                                            f"named '{f.stem}' to extend", str(f), 1)])
            out[f.stem] = f"xsigma_extend_{f.stem}"
        return out

    def python_extensions(self) -> list[dict[str, str]]:
        d = self._ext_dir()
        if d is None:
            return []
        out = []
        for f in sorted(d.glob("*.py")):
            cls = next((c for c in self.module.classes if c.name == f.stem
                        and c.kind == "handle"), None)
            if cls is None:
                raise BindError([Diagnostic(Severity.ERROR, f"{f}: no exposed handle class "
                                            f"named '{f.stem}' to extend", str(f), 1)])
            out.append({"module": f.stem, "cls": self.py_names[cls.qualname], "path": str(f)})
        return out


def module_doc(module: Module) -> Any:
    from xsigma_bind.model.api import Doc

    return Doc(brief=f"Python bindings for {module.name}, generated by XsigmaBind.")


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line else line for line in text.splitlines())


_CASTER = """template <>
struct type_caster<{T}>
{{
public:
    PYBIND11_TYPE_CASTER({T}, {hint});

    bool load(handle src, bool convert)
    {{
        (void)convert;
{load}
    }}

    static handle cast(const {T}& src, return_value_policy /*policy*/, handle /*parent*/)
    {{
{cast}
    }}
}};
"""


def _environment(override: Path | None) -> jinja2.Environment:
    loaders: list[jinja2.BaseLoader] = []
    if override is not None:
        d = override / "python"
        if d.is_dir() and any(d.glob("*.j2")):
            warnings.warn(f"XsigmaBind: using template overrides from {d}; they tie the "
                          "project to template internals and may break on upgrade",
                          stacklevel=2)
            loaders.append(jinja2.FileSystemLoader(str(d)))
    loaders.append(jinja2.FileSystemLoader(str(TEMPLATES)))
    return jinja2.Environment(loader=jinja2.ChoiceLoader(loaders), autoescape=False,
                              trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True,
                              undefined=jinja2.StrictUndefined)


class PythonBackend:
    name: ClassVar[str] = "python"
    schema_versions: ClassVar[tuple[int, ...]] = (1,)
    implemented: ClassVar[bool] = True

    def outputs(self, spec: OutputSpec) -> list[str]:
        pkg_dir = "python/" + (spec.package or spec.module.lower()).replace(".", "/")
        out = ["cpp/xsigma_bind_casters.h", "cpp/module.cpp"]
        out += [f"cpp/{naming.header_id(h)}.cpp" for h in sorted(spec.headers)]
        out.append(f"{pkg_dir}/__init__.py")
        py_ext = sorted(Path(f).stem for f in spec.extension_files if f.endswith(".py"))
        out += [f"{pkg_dir}/_extensions/{n}.py" for n in py_ext]
        if py_ext:
            out.append(f"{pkg_dir}/_extensions/__init__.py")
        return out

    def generate(self, module: Module, index: TypeIndex,
                 options: GenerateOptions) -> list[GeneratedFile]:
        gen = _Generator(module, index, options)
        files = gen.run()
        for d in gen.diags:
            warnings.warn(d.format(), stacklevel=2)
        return files
