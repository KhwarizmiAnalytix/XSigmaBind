# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""What every backend needs to know about a model, independent of the target language."""

from __future__ import annotations

from xsigma_bind.model.api import Class, Function, Module, TypeIndex, TypeRef


def selected(only: list[str], *languages: str) -> bool:
    """Whether a declaration limited by ``ONLY(...)`` is bound for one of ``languages``."""
    return not only or not set(only).isdisjoint(languages)


def arities(fn: Function) -> list[int]:
    """How many arguments a caller may pass; C++ fills in the other defaults."""
    required = 0
    for i, p in enumerate(fn.params):
        if p.default is None and not p.default_opaque:
            required = i + 1
    return list(range(required, len(fn.params) + 1))


def virtuals(cls: Class, index: TypeIndex) -> list[tuple[Function, str]]:
    """Virtual methods a forwarding class must override, most-derived first."""
    out: list[tuple[Function, str]] = []
    seen: set[tuple[str, tuple[str, ...], bool]] = set()
    for owner_name in [cls.qualname, *cls.ancestors]:
        owner = index.classes.get(owner_name)
        if owner is None:
            continue
        for m in owner.methods:
            if not m.virtual or m.kind == "static":
                continue
            key = (m.name, tuple(p.type.cpp for p in m.params), m.const)
            if key in seen:
                continue
            seen.add(key)
            if m.final:
                continue
            if m.access == "private" and not m.pure:
                continue
            out.append((m, owner_name))
    return out


def ordered_classes(module: Module, *languages: str) -> list[Class]:
    local = {c.qualname: c for c in module.classes
             if c.kind == "handle" and selected(c.only, *languages)}
    done: list[str] = []

    def visit(name: str, stack: tuple[str, ...]) -> None:
        if name in done or name not in local or name in stack:
            return
        cls = local[name]
        parent = name.rsplit("::", 1)[0] if "::" in name else ""
        for dep in [*cls.effective_bases, parent]:
            visit(dep, (*stack, name))
        done.append(name)

    for name in sorted(local):
        visit(name, ())
    return [local[n] for n in done]


def crossing_problem(t: TypeRef, result: bool, index: TypeIndex) -> str:
    """Why a caller outside C++ cannot pass (or get) a ``t``; "" when it can."""
    is_object = t.category == "record" and index.classes[t.name].kind == "handle"
    if t.ref == "pointer" and not is_object and t.category != "string":
        return "pointers are only supported to exposed classes"
    if not result and not is_object and t.ref == "lvalue" and not t.const:
        return "the caller would not see changes made through a non-const reference"
    if not result and is_object and t.ref == "rvalue":
        return "an object shared with the caller cannot be moved from"
    if result and t.category == "function":
        return "returning a function is not supported"
    for x in t.walk()[1:]:
        if t.category != "function" and x.category in ("function", "span", "string_view"):
            return f"{x.category} inside {t.category} is not supported"
        if x.category == "shared_ptr" and x.args[0].category != "record":
            return "std::shared_ptr is only supported to exposed classes"
    if t.category == "shared_ptr" and t.args[0].category != "record":
        return "std::shared_ptr is only supported to exposed classes"
    return ""
