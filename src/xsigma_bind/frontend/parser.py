# SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial

"""Walk the libclang AST of a library's public headers and build the API model.

Only declarations located under one of the module's include directories are read,
and only those the annotations select:

* a class / struct / enum / free function / alias with ``EXPOSE``;
* on an exposed class, every public constructor, method, operator, field and nested
  enum (``HIDE`` opts a member out);
* for ``EXTENSIBLE`` classes, every virtual method regardless of access (the
  forwarding class must override all of them) and protected constructors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import clang.cindex as ci  # type: ignore[import-untyped]

from xsigma_bind import WRAP_DEFINE, __version__
from xsigma_bind import annotations as annot
from xsigma_bind.diagnostics import BindError, DiagnosticSink
from xsigma_bind.frontend import flags as flagmod
from xsigma_bind.frontend import libclang
from xsigma_bind.frontend.headers import annotated_headers, digest, discover_headers
from xsigma_bind.frontend.types import TypeMapper, qualname
from xsigma_bind.model import api
from xsigma_bind.model.docs import parse_comment

C = ci.CursorKind
TK = ci.TokenKind
ESK = ci.ExceptionSpecificationKind

_CLASS_KINDS = (C.CLASS_DECL, C.STRUCT_DECL)
_ACCESS = {
    ci.AccessSpecifier.PUBLIC: "public",
    ci.AccessSpecifier.PROTECTED: "protected",
    ci.AccessSpecifier.PRIVATE: "private",
}
_NOEXCEPT = (ESK.BASIC_NOEXCEPT, ESK.COMPUTED_NOEXCEPT, ESK.DYNAMIC_NONE)
_UNARY_OK = {"-", "+", "~", "!"}


@dataclass
class ParseOptions:
    module: str
    prefix: str
    include_dirs: list[Path]
    #: Headers to parse, all of them; empty: the annotated ones under ``include_dirs``.
    headers: list[Path] = field(default_factory=list)
    namespace: str = ""
    package: str = ""
    excel_prefix: str = ""
    version: str = ""
    std: str = "c++20"
    flags: list[str] = field(default_factory=list)
    libclang: str | None = None


@dataclass
class ParseResult:
    module: api.Module
    #: Unexposed project classes reachable as public bases of exposed classes; their
    #: public members are copied into the derived classes during resolution.
    support: dict[str, api.Class]
    diagnostics: DiagnosticSink


def _is_virtual_base(cursor: Any) -> bool:
    if hasattr(cursor, "is_virtual_base"):  # libclang >= 19 bindings
        return bool(cursor.is_virtual_base())
    return bool(ci.conf.lib.clang_isVirtualBase(cursor))


def _annotations(cursor: Any) -> annot.Annotations:
    return annot.parse([c.spelling for c in cursor.get_children() if c.kind == C.ANNOTATE_ATTR])


def _join_tokens(tokens: list[str]) -> str:
    out = ""
    for tok in tokens:
        if out and (out[-1].isalnum() or out[-1] in "_\"'") and (tok[0].isalnum() or tok[0] in "_\"'"):
            out += " "
        out += tok
    return out


class _Parser:
    def __init__(self, opts: ParseOptions, sink: DiagnosticSink) -> None:
        self.opts = opts
        self.sink = sink
        self.roots = [r.resolve() for r in opts.include_dirs]
        self.file_cache: dict[str, str | None] = {}
        self.mapper = TypeMapper()
        self.tu: Any = None
        self.local_class_cursors: dict[str, Any] = {}
        self.seen_usr: set[str] = set()
        self.module = api.Module(
            name=opts.module, prefix=opts.prefix, namespace=opts.namespace,
            package=opts.package, excel_prefix=opts.excel_prefix, version=opts.version,
            generator=f"XsigmaBind {__version__}")

    # ------------------------------------------------------------------ helpers
    def rel(self, cursor: Any) -> str | None:
        f = cursor.location.file
        if f is None:
            return None
        name = f.name
        if name not in self.file_cache:
            real = Path(name).resolve()
            hit: str | None = None
            for root in self.roots:
                try:
                    hit = real.relative_to(root).as_posix()
                    break
                except ValueError:
                    continue
            self.file_cache[name] = hit
        return self.file_cache[name]

    def loc(self, cursor: Any) -> api.Location:
        return api.Location(self.rel(cursor) or "", cursor.location.line)

    def report(self, ann: annot.Annotations, cursor: Any) -> None:
        for problem in ann.problems:
            loc = self.loc(cursor)
            self.sink.error(problem, loc.file, loc.line)

    def skip(self, name: str, reason: str, cursor: Any) -> None:
        self.module.skipped.append(api.Skipped(name, reason, self.loc(cursor)))

    def doc(self, cursor: Any) -> api.Doc:
        return parse_comment(cursor.raw_comment, cursor.brief_comment)

    # ------------------------------------------------------------------ parse
    def build_args(self) -> list[str]:
        info = libclang.configure(self.opts.libclang)
        args = ["-x", "c++", f"-std={self.opts.std}", f"-D{WRAP_DEFINE}",
                "-Wno-unknown-attributes", "-Wno-pragma-once-outside-header"]
        args += list(self.opts.flags)
        args += [f"-I{r}" for r in self.roots]
        args += flagmod.platform_defaults(args)
        if info.resource_dir and not any(a.startswith("-resource-dir") for a in args):
            args += ["-resource-dir", info.resource_dir]
        return args

    def translation_unit(self, extra: str = "") -> Any:
        headers = self.opts.headers or discover_headers(self.roots)
        if not headers:
            self.sink.error("no headers to parse", hint="pass --headers or --include-dir")
            raise BindError(self.sink.errors)
        # Every public header is recorded, parsed or not: backends write one source per
        # header, and build systems need that list before anything is parsed.
        self.module.headers = sorted({self.rel_path(h) for h in headers})
        if len(self.roots) == 1:
            self.module.headers_digest = digest(self.roots[0], self.module.headers)
        if not self.opts.headers:
            headers = annotated_headers(headers, self.opts.prefix)
            if not headers:
                self.sink.error(
                    f"no header under {', '.join(str(r) for r in self.roots)} uses "
                    f"{self.opts.prefix}_EXPOSE",
                    hint="annotate the API (docs/annotations.md), or check --include-dir")
                raise BindError(self.sink.errors)
        source = "".join(f'#include "{h.as_posix()}"\n' for h in headers) + extra
        args = self.build_args()
        index = ci.Index.create()
        tu = index.parse("xsigma_bind_all.cpp", args=args,
                         unsaved_files=[("xsigma_bind_all.cpp", source)],
                         options=ci.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES)
        errors = [d for d in tu.diagnostics if d.severity >= ci.Diagnostic.Error]
        if errors:
            for d in errors[:25]:
                f = d.location.file.name if d.location.file else ""
                self.sink.error(d.spelling, f, d.location.line)
            info = libclang.configure(self.opts.libclang)
            self.sink.error(
                f"the headers do not parse with {info.version} ({info.source}); "
                f"{len(errors)} error(s)",
                hint=f"check the include paths/defines, or point {libclang.ENV_LIBCLANG} at a "
                     "libclang that matches the system C++ standard library",
                related=(f"arguments: {' '.join(args)}",))
            raise BindError(self.sink.errors)
        return tu

    def rel_path(self, header: Path) -> str:
        real = header.resolve()
        for root in self.roots:
            try:
                return real.relative_to(root).as_posix()
            except ValueError:
                continue
        return real.name

    def run(self) -> ParseResult:
        tu = self.translation_unit()
        self.tu = tu
        # Annotated aliases of template specializations: libclang does not show the
        # members of an instantiated specialization, so members are read from the
        # template pattern. Their spelled types (``const T &``) are resolved by a
        # second parse that declares one probe alias per type with the template
        # arguments substituted (``using __xsb_probe_0_1 = const double &;``).
        probes = self.plan_alias_probes(tu.cursor)
        if probes:
            tu = self.translation_unit("".join(probes))
            self.tu = tu
        self.mapper = TypeMapper(self.alias_map(tu.cursor))
        if probes:
            self.collect_probes(tu.cursor)
        self.visit_scope(tu.cursor)
        support = self.support_classes()
        return ParseResult(self.module, support, self.sink)

    # ------------------------------------------------------------------ aliases
    def find_aliases(self, scope: Any) -> list[Any]:
        out: list[Any] = []
        for c in scope.get_children():
            if c.kind in (C.NAMESPACE, C.LINKAGE_SPEC):
                if c.kind == C.NAMESPACE and self.rel(c) is None:
                    continue
                out += self.find_aliases(c)
            elif c.kind in (C.TYPE_ALIAS_DECL, C.TYPEDEF_DECL) and self.rel(c) is not None:
                if _annotations(c).expose:
                    out.append(c)
        return out

    @staticmethod
    def pattern_of(alias: Any) -> Any:
        decl = alias.underlying_typedef_type.get_canonical().get_declaration()
        pattern = ci.conf.lib.clang_getSpecializedCursorTemplate(decl)
        return pattern if pattern is not None and pattern.kind == C.CLASS_TEMPLATE else None

    @staticmethod
    def _member_type_spellings(pattern: Any) -> list[str]:
        out: list[str] = []
        for c in pattern.get_children():
            types: list[Any] = []
            if c.kind in (C.CXX_METHOD, C.CONSTRUCTOR):
                types = [c.result_type] if c.kind == C.CXX_METHOD else []
                types += [a.type for a in c.get_arguments()]
            elif c.kind in (C.FIELD_DECL, C.VAR_DECL):
                types = [c.type]
            for t in types:
                if t.spelling not in out:
                    out.append(t.spelling)
        return out

    def plan_alias_probes(self, scope: Any) -> list[str]:
        import re

        self.probe_plan: dict[str, tuple[str, str]] = {}  # probe name -> (alias, spelling)
        out: list[str] = []
        for k, alias in enumerate(self.find_aliases(scope)):
            pattern = self.pattern_of(alias)
            if pattern is None:
                continue
            names = [c.spelling for c in pattern.get_children()
                     if c.kind == C.TEMPLATE_TYPE_PARAMETER]
            canon = alias.underlying_typedef_type.get_canonical()
            args = [TypeMapper().make(canon.get_template_argument_type(i)).cpp
                    for i in range(canon.get_num_template_arguments())]
            subst = dict(zip(names, args))
            ns = qualname(pattern.semantic_parent)
            for i, spelling in enumerate(self._member_type_spellings(pattern)):
                text = re.sub(r"\b(" + "|".join(map(re.escape, subst)) + r")\b",
                              lambda m: subst[m.group(1)], spelling) if subst else spelling
                probe = f"__xsb_probe_{k}_{i}"
                self.probe_plan[probe] = (qualname(alias), spelling)
                decl = f"using {probe} = {text};"
                out.append(f"namespace {ns} {{ {decl} }}\n" if ns else decl + "\n")
        return out

    def collect_probes(self, scope: Any) -> None:
        for c in scope.get_children():
            if c.kind == C.NAMESPACE:
                self.collect_probes(c)
            elif c.kind == C.TYPE_ALIAS_DECL and c.spelling in self.probe_plan:
                alias, spelling = self.probe_plan[c.spelling]
                self.mapper.subst.setdefault(alias, {})[spelling] = \
                    self.mapper.make(c.underlying_typedef_type)

    def alias_map(self, scope: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for c in scope.get_children():
            if c.kind in (C.NAMESPACE, C.LINKAGE_SPEC):
                if c.kind == C.NAMESPACE and self.rel(c) is None:
                    continue
                out.update(self.alias_map(c))
            elif c.kind in (C.TYPE_ALIAS_DECL, C.TYPEDEF_DECL) and self.rel(c) is not None:
                if _annotations(c).expose:
                    out[c.underlying_typedef_type.get_canonical().spelling] = qualname(c)
        return out

    # ------------------------------------------------------------------ walking
    def visit_scope(self, scope: Any) -> None:
        for c in scope.get_children():
            kind = c.kind
            if kind in (C.NAMESPACE, C.LINKAGE_SPEC):
                if kind == C.NAMESPACE and (self.rel(c) is None or c.spelling == "std"):
                    continue
                self.visit_scope(c)
                continue
            if self.rel(c) is None:
                continue
            if kind in _CLASS_KINDS:
                if not c.is_definition():
                    ann = _annotations(c)
                    if ann.expose:
                        self.report(ann, c)
                    continue
                self.local_class_cursors[qualname(c)] = c
                ann = _annotations(c)
                self.report(ann, c)
                if ann.expose:
                    self.add_class(c, ann)
            elif kind == C.ENUM_DECL and c.is_definition():
                ann = _annotations(c)
                self.report(ann, c)
                if ann.expose:
                    self.module.enums.append(self.build_enum(c, ann, None))
            elif kind == C.FUNCTION_DECL:
                ann = _annotations(c)
                self.report(ann, c)
                if ann.expose and c.get_usr() not in self.seen_usr:
                    self.seen_usr.add(c.get_usr())
                    fn = self.build_function(c, ann, "function", None)
                    if fn is not None:
                        self.module.functions.append(fn)
            elif kind in (C.TYPE_ALIAS_DECL, C.TYPEDEF_DECL):
                ann = _annotations(c)
                self.report(ann, c)
                if ann.expose:
                    self.add_alias(c, ann)
            elif kind in (C.CLASS_TEMPLATE, C.FUNCTION_TEMPLATE):
                ann = _annotations(c)
                if ann.expose:
                    loc = self.loc(c)
                    self.sink.error(
                        f"template '{qualname(c)}' cannot be exposed directly",
                        loc.file, loc.line,
                        hint="expose an explicit instantiation through an annotated alias: "
                             f"`using {c.spelling}_d {self.opts.prefix}_EXPOSE = "
                             f"{c.spelling}<double>;`")

    def add_alias(self, cursor: Any, ann: annot.Annotations) -> None:
        pattern = self.pattern_of(cursor)
        if pattern is None:
            loc = self.loc(cursor)
            self.sink.error(f"exposed alias '{qualname(cursor)}' must name a class template "
                            "specialization", loc.file, loc.line)
            return
        self.mapper.active = self.mapper.subst.get(qualname(cursor), {})
        try:
            cls = self.build_class(pattern, ann, alias=cursor)
        finally:
            self.mapper.active = None
        self.module.classes.append(cls)

    def add_class(self, cursor: Any, ann: annot.Annotations) -> None:
        cls = self.build_class(cursor, ann)
        self.module.classes.append(cls)

    # ------------------------------------------------------------------ classes
    def build_class(self, cursor: Any, ann: annot.Annotations, alias: Any = None,
                    exposed: bool = True) -> api.Class:
        q = qualname(alias) if alias is not None else qualname(cursor)
        name = alias.spelling if alias is not None else cursor.spelling
        where = alias if alias is not None else cursor
        cls = api.Class(
            qualname=q, name=name, exposed_name=ann.name or name,
            header=self.rel(where) or "", extensible=ann.extensible,
            abstract=bool(cursor.is_abstract_record()), only=ann.only,
            alias_of=alias.underlying_typedef_type.get_canonical().spelling if alias is not None else None,
            doc=self.doc(where), location=self.loc(where))
        if ann.value:
            cls.kind, cls.value_kind = "value", ann.value
        declared_ctor = False
        copy_ok = True
        for c in cursor.get_children():
            k = c.kind
            access = _ACCESS.get(c.access_specifier, "public")
            if k == C.CXX_FINAL_ATTR:
                cls.final = True
            elif k == C.CXX_BASE_SPECIFIER:
                base_decl = c.type.get_canonical().get_declaration()
                cls.bases.append(api.Base(name=qualname(base_decl) or c.type.spelling,
                                          access=access, virtual=_is_virtual_base(c)))
                if _is_virtual_base(c):
                    cls.polymorphic = True
            elif k == C.CONSTRUCTOR:
                declared_ctor = True
                if c.is_copy_constructor():
                    if c.is_deleted_method() or access != "public":
                        copy_ok = False
                    continue
                if c.is_move_constructor():
                    continue
                if c.is_deleted_method():
                    continue
                if access == "public" or (access == "protected" and cls.extensible):
                    fn = self.build_function(c, _annotations(c), "constructor", cls, access)
                    if fn is not None:
                        cls.constructors.append(fn)
            elif k == C.DESTRUCTOR:
                if c.is_virtual_method():
                    cls.has_virtual_destructor = True
                    cls.polymorphic = True
            elif k == C.CXX_METHOD:
                if c.is_virtual_method():
                    cls.polymorphic = True
                if c.is_deleted_method():
                    continue
                if access != "public" and not (c.is_virtual_method() and cls.extensible):
                    continue
                m_ann = _annotations(c)
                self.report(m_ann, c)
                fn = self.build_function(c, m_ann, "method", cls, access)
                if fn is not None:
                    cls.methods.append(fn)
            elif k == C.FUNCTION_TEMPLATE and access == "public":
                if not _annotations(c).hide:
                    self.skip(f"{q}::{c.spelling}", "member template", c)
            elif k == C.CONVERSION_FUNCTION and access == "public":
                if not _annotations(c).hide:
                    self.skip(f"{q}::{c.spelling}", "conversion operator", c)
            elif k in (C.FIELD_DECL, C.VAR_DECL) and access == "public":
                f_ann = _annotations(c)
                self.report(f_ann, c)
                if f_ann.hide:
                    continue
                t = self.mapper.make(c.type)
                cls.fields.append(api.Field(
                    name=c.spelling, exposed_name=f_ann.name or c.spelling, type=t,
                    readonly=t.const or c.type.is_const_qualified(), static=k == C.VAR_DECL,
                    only=f_ann.only, doc=self.doc(c), location=self.loc(c)))
            elif k == C.ENUM_DECL and access == "public" and c.is_definition() and exposed:
                e_ann = _annotations(c)
                self.report(e_ann, c)
                if not e_ann.hide:
                    enum = self.build_enum(c, e_ann, q)
                    self.module.enums.append(enum)
                    cls.enums.append(enum.qualname)
            elif k in _CLASS_KINDS and access == "public" and c.is_definition():
                n_ann = _annotations(c)
                self.report(n_ann, c)
                self.local_class_cursors[qualname(c)] = c
                if n_ann.expose and exposed:
                    self.add_class(c, n_ann)
            elif k == C.USING_DECLARATION:
                cls.using_names.append(c.spelling)
            elif k == C.FRIEND_DECL and exposed:
                for fc in c.get_children():
                    if fc.kind == C.FUNCTION_DECL:
                        f_ann = _annotations(fc)
                        self.report(f_ann, fc)
                        if f_ann.expose and fc.get_usr() not in self.seen_usr:
                            self.seen_usr.add(fc.get_usr())
                            fn = self.build_function(fc, f_ann, "function", None)
                            if fn is not None:
                                self.module.functions.append(fn)
        if not declared_ctor and (not cls.abstract or cls.extensible):
            cls.constructors.append(api.Function(
                name=cls.name, exposed_name="__init__", kind="constructor",
                location=cls.location))
        cls.default_constructible = not cls.abstract and any(
            c.access == "public" and all(p.default is not None or p.default_opaque
                                         for p in c.params)
            for c in cls.constructors)
        cls.copyable = copy_ok
        if ann.threadsafe:  # THREADSAFE on a class applies to all its members
            for fn in cls.all_functions():
                fn.threadsafe = True
        return cls

    def build_enum(self, cursor: Any, ann: annot.Annotations, parent: str | None) -> api.Enum:
        values = [api.EnumValue(c.spelling, int(c.enum_value),
                                parse_comment(c.raw_comment, c.brief_comment).brief)
                  for c in cursor.get_children() if c.kind == C.ENUM_CONSTANT_DECL]
        return api.Enum(
            qualname=qualname(cursor), name=cursor.spelling, exposed_name=ann.name or "",
            header=self.rel(cursor) or "", underlying=cursor.enum_type.get_canonical().spelling,
            scoped=bool(cursor.is_scoped_enum()), values=values, parent=parent, only=ann.only,
            doc=self.doc(cursor), location=self.loc(cursor))

    # ------------------------------------------------------------------ functions
    def build_function(self, cursor: Any, ann: annot.Annotations, kind: str,
                       cls: api.Class | None, access: str = "public") -> api.Function | None:
        name = cursor.spelling
        owner = cls.qualname if cls else qualname(cursor.semantic_parent)
        display = f"{owner}::{name}" if owner else name
        virtual = bool(kind == "method" and cursor.is_virtual_method())
        if ann.hide and not virtual:
            return None
        if name == "operator=":
            return None  # bindings share objects; they never assign them
        if cursor.type.is_function_variadic():
            self.skip(display, "variadic function", cursor)
            return None
        if kind == "method":
            rq = cursor.type.get_ref_qualifier()
            if rq == ci.RefQualifierKind.RVALUE:
                self.skip(display, "rvalue-ref-qualified method", cursor)
                return None
            if cursor.is_static_method():
                kind = "static"
            elif name.startswith("operator"):
                kind = "operator"
        params = [self.build_param(a, i) for i, a in enumerate(cursor.get_arguments())]
        returns = (api.TypeRef("void", "void") if kind == "constructor"
                   else self.mapper.make(cursor.result_type))
        fn = api.Function(
            name=name, exposed_name=ann.name or ("__init__" if kind == "constructor" else name),
            kind=kind, params=params, returns=returns, access=access,
            const=bool(kind in ("method", "operator") and cursor.is_const_method()),
            noexcept=cursor.exception_specification_kind in _NOEXCEPT,
            virtual=virtual, pure=bool(virtual and cursor.is_pure_virtual_method()),
            final=any(c.kind == C.CXX_FINAL_ATTR for c in cursor.get_children()),
            override_only=bool(ann.hide or access != "public"),
            property=ann.property, threadsafe=ann.threadsafe, excel=ann.excel, only=ann.only,
            doc=self.doc(cursor), location=self.loc(cursor))
        if kind == "function":
            scope = qualname(cursor.semantic_parent)
            fn.qualname = f"{scope}::{name}" if scope else name
        if kind == "constructor" and access == "protected":
            fn.override_only = False  # callable by script subclasses through the trampoline
        if kind == "operator" and len(params) == 0 and name[len("operator"):] not in _UNARY_OK:
            self.skip(display, "unsupported unary operator", cursor)
            return None
        return fn

    def build_param(self, cursor: Any, index: int) -> api.Param:
        t = self.mapper.make(cursor.type)
        p = api.Param(name=cursor.spelling or f"arg{index}", type=t)
        tokens = list(cursor.get_tokens())
        depth = 0
        eq = -1
        for i, tok in enumerate(tokens):
            s = tok.spelling
            if s in "([{":
                depth += 1
            elif s in ")]}":
                depth -= 1
            elif s == "=" and depth == 0:
                eq = i
                break
        if eq < 0:
            return p
        expr_tokens = tokens[eq + 1:]
        p.default_spelling = _join_tokens([t.spelling for t in expr_tokens])
        rebuilt = self.qualify_expression(expr_tokens)
        if rebuilt is None:
            p.default_opaque = True
            return p
        if rebuilt.startswith("{"):
            rebuilt = t.base_cpp + rebuilt
        p.default = rebuilt
        return p

    def qualify_expression(self, tokens: list[Any]) -> str | None:
        """Rewrite a default argument with fully qualified names, or None if it uses
        something that cannot be named from generated code (macros, private members)."""
        out: list[str] = []
        prev = ""
        for tok in tokens:
            s = tok.spelling
            if tok.kind == TK.IDENTIFIER and prev not in ("::", ".", "->"):
                cur = ci.Cursor.from_location(self.tu, tok.location)
                ref = cur.referenced if cur is not None else None
                if ref is None or ref.kind == C.MACRO_DEFINITION:
                    return None
                if ref.kind in (C.PARM_DECL, C.TEMPLATE_TYPE_PARAMETER):
                    return None
                if ref.access_specifier in (ci.AccessSpecifier.PRIVATE,
                                            ci.AccessSpecifier.PROTECTED):
                    return None
                parent = ref.semantic_parent
                scope = qualname(parent) if parent is not None else ""
                if ref.kind == C.NAMESPACE or not scope:
                    out.append(qualname(ref) or s)
                else:
                    out.append(f"{scope}::{s}")
            else:
                out.append(s)
            prev = s
        return _join_tokens(out)

    # ------------------------------------------------------------------ support
    def support_classes(self) -> dict[str, api.Class]:
        """Unexposed local classes used as public bases of exposed classes."""
        exposed = {c.qualname for c in self.module.classes}
        out: dict[str, api.Class] = {}
        todo = [b.name for c in self.module.classes for b in c.bases if b.access == "public"]
        while todo:
            name = todo.pop()
            if name in exposed or name in out or name not in self.local_class_cursors:
                continue
            cls = self.build_class(self.local_class_cursors[name], annot.Annotations(),
                                   exposed=False)
            out[name] = cls
            todo += [b.name for b in cls.bases if b.access == "public"]
        return out


def parse(opts: ParseOptions) -> ParseResult:
    sink = DiagnosticSink()
    parser = _Parser(opts, sink)
    return parser.run()
