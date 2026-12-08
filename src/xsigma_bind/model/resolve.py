# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""Turn a freshly parsed module into a resolved one.

* Enum names: ``X_enum`` -> ``X``, or ``X_type`` when that collides with a class.
* Overload suffixes for the C ABI (``fraction__date_date``).
* Inheritance (plan section 4.1): effective exposed bases, members copied from
  unexposed public bases, the transitive ancestor list (the cast table row), and
  whether each class takes part in an exposed class hierarchy.
"""

from __future__ import annotations

import copy

from xsigma_bind.model import naming
from xsigma_bind.model.api import Class, Function, Module, TypeIndex, TypeRef
from xsigma_bind.model.io import canonical_order


def _type_token(t: TypeRef) -> str:
    if t.category in ("record", "enum"):
        return t.name.split("::")[-1]
    if t.category in ("string", "string_view"):
        return "string"
    if t.category == "builtin":
        return t.base_cpp.replace("std::", "").replace(" ", "_")
    if t.args:
        return t.category + "_" + "_".join(_type_token(a) for a in t.args)
    return t.category


def overload_suffix(fn: Function) -> str:
    return "_".join(_type_token(p.type) for p in fn.params) or "void"


def _assign_suffixes(functions: list[Function]) -> None:
    groups: dict[str, list[Function]] = {}
    for fn in functions:
        if fn.override_only:
            continue
        groups.setdefault(fn.exposed_name, []).append(fn)
    for group in groups.values():
        if len(group) < 2:
            continue
        used: dict[str, int] = {}
        for fn in group:
            suffix = overload_suffix(fn) + ("_const" if fn.const and any(
                g is not fn and overload_suffix(g) == overload_suffix(fn) for g in group) else "")
            n = used.get(suffix, 0)
            used[suffix] = n + 1
            fn.overload_suffix = suffix if n == 0 else f"{suffix}_{n}"


def _name_enums(module: Module) -> None:
    taken = {naming.pascal(c.exposed_name) for c in module.classes}
    for enum in module.enums:
        if enum.exposed_name:
            continue
        base = naming.enum_base_name(enum.name)
        enum.exposed_name = base + "_type" if naming.pascal(base) in taken else base


def _copy_inherited(cls: Class, support: dict[str, Class], index: TypeIndex,
                    seen: set[str]) -> list[str]:
    """Effective exposed bases of ``cls``; copies members of unexposed bases into it."""
    effective: list[str] = []
    own = {m.name for m in cls.methods} | set(cls.using_names)
    for base in cls.bases:
        if base.access != "public":
            continue
        if base.name in index.classes:
            base.exposed = True
            effective.append(base.name)
            continue
        hidden = support.get(base.name)
        if hidden is None or base.name in seen:
            continue
        seen.add(base.name)
        for m in hidden.methods:
            if m.name in own or m.override_only:
                continue
            cm = copy.deepcopy(m)
            cm.inherited_from = cm.inherited_from or hidden.qualname
            cls.methods.append(cm)
            own.add(m.name)
        for f in hidden.fields:
            if all(f.name != g.name for g in cls.fields):
                cls.fields.append(copy.deepcopy(f))
        cls.polymorphic = cls.polymorphic or hidden.polymorphic
        effective += _copy_inherited(hidden, support, index, seen)
    return effective


def resolve(module: Module, support: dict[str, Class] | None = None,
            imported: list[Module] | None = None) -> TypeIndex:
    support = support or {}
    canonical_order(module)
    _name_enums(module)
    index = TypeIndex(module, imported or [])

    for cls in module.classes:
        cls.effective_bases = _copy_inherited(cls, support, index, set())

    def ancestors(name: str, stack: tuple[str, ...] = ()) -> list[str]:
        cls = index.classes.get(name)
        if cls is None or name in stack:
            return []
        out: list[str] = []
        for b in cls.effective_bases:
            for a in [b, *ancestors(b, (*stack, name))]:
                if a not in out:
                    out.append(a)
        return out

    derived_of: set[str] = set()
    for cls in module.classes:
        cls.ancestors = ancestors(cls.qualname)
        derived_of.update(cls.ancestors)
        for a in cls.ancestors:
            base = index.classes.get(a)
            if base is not None and base.polymorphic:
                cls.polymorphic = True
    for cls in module.classes:
        cls.in_hierarchy = bool(cls.ancestors) or cls.qualname in derived_of

    for cls in module.classes:
        _assign_suffixes(cls.constructors)
        _assign_suffixes(cls.methods)
    _assign_suffixes(module.functions)
    return index
