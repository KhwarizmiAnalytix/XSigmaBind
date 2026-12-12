# Annotation reference

For library authors: how to mark the C++ API that XsigmaBind exposes.

## Macro block

Each library defines its own macro family in its export header. The prefix matches the
library's `*_API` macros. XsigmaBind only reads the `xsigma:` strings, so libraries share
no header.

```cpp
// __XSIGMA_WRAP__ is defined only while XsigmaBind parses the headers (with libclang,
// so __clang__ is set). The __clang__ check also lets a build compile the headers with
// __XSIGMA_WRAP__ defined on any compiler, e.g. for an annotation build check.
#if defined(__XSIGMA_WRAP__) && defined(__clang__)
#define DATETIME_EXPOSE      __attribute__((annotate("xsigma:expose")))
#define DATETIME_HIDE        __attribute__((annotate("xsigma:hide")))
#define DATETIME_NAME(n)     __attribute__((annotate("xsigma:name=" n)))
#define DATETIME_EXCEL(n)    __attribute__((annotate("xsigma:excel=" n)))
#define DATETIME_ONLY(langs) __attribute__((annotate("xsigma:only=" langs)))  // "python,csharp"
#define DATETIME_PROPERTY    __attribute__((annotate("xsigma:property")))
#define DATETIME_THREADSAFE  __attribute__((annotate("xsigma:threadsafe")))
#define DATETIME_VALUE(kind) __attribute__((annotate("xsigma:value=" #kind)))
#define DATETIME_EXTENSIBLE  __attribute__((annotate("xsigma:extensible")))
#else
#define DATETIME_EXPOSE
#define DATETIME_HIDE
#define DATETIME_NAME(n)
#define DATETIME_EXCEL(n)
#define DATETIME_ONLY(langs)
#define DATETIME_PROPERTY
#define DATETIME_THREADSAFE
#define DATETIME_VALUE(kind)
#define DATETIME_EXTENSIBLE
#endif
```

In normal builds the macros expand to nothing, so they cost nothing on MSVC, GCC or
Clang. Keep the macro values unaligned if the library's clang-format style says so
(DateTime's does).

To catch misplaced macros in the normal build, compile one file that includes every
annotated header with `__XSIGMA_WRAP__` defined and `-Werror=ignored-attributes`
(DateTime: `Testing/Cxx/binding_annotations_check.cpp`). Clang rejects, for example,
`DATETIME_EXPOSE class date` (the macro must come after `class`).

Standard attributes come first: write `DATETIME_NODISCARD DATETIME_HIDE static int f();`,
not `DATETIME_HIDE DATETIME_NODISCARD …`. An unknown `xsigma:` tag (for example a typo such as `xsigma:exposee`) fails the
parse.

## Placement

| Declaration | Where the macro goes |
|---|---|
| Class / struct | `class DATETIME_EXPOSE date { … };` (after any `*_VISIBILITY` macro) |
| Enum | `enum class DATETIME_EXPOSE frequency_enum : int { … };` |
| Member | `DATETIME_HIDE void helper();` (before the declaration) |
| Free function | `DATETIME_EXPOSE double f(…);` (on the declaration in the header) |
| Template instantiation | `using matrix_d DATETIME_EXPOSE = matrix<double>;` |

## Tags

| Tag | Meaning |
|---|---|
| `EXPOSE` | Bind this class, enum, free function or template alias. On a class, every public constructor, method, static method, operator, field and nested enum is bound. |
| `HIDE` | Leave out one public member. Hidden virtual methods are still overridden by the forwarding class, but scripts can't call them. |
| `NAME("x")` | Language-neutral exposed name; each language then applies its case rule. |
| `EXCEL("P.X")` | Excel function name. Needed on overloads that differ in more than extra parameters at the end, when Excel is a target language. |
| `ONLY("python,…")` | Bind only for these languages: `python`, `capi`, `csharp`, `java`, `excel`. |
| `PROPERTY` | A getter becomes a property; a matching `set_<name>(x)` makes it writable. |
| `THREADSAFE` | Safe to call concurrently. Registered thread-safe in Excel; in Python the call runs without the GIL, so C++ worker threads it starts can call script overrides. On a class, it applies to every member. |
| `VALUE(kind)` | Converted to a native type rather than wrapped (see below). |
| `EXTENSIBLE` | Scripts may subclass it. Needs a virtual destructor and must not be `final`. More than three pure-virtual methods triggers a warning. So does a `noexcept` virtual method: C++ cannot pass on an error raised by the script, so the process ends. |

## Value kinds

| Kind | Members used | Python ([other languages](languages.md)) |
|---|---|---|
| `ymd` | `T()`, `T(int, int, int)`, `int year()`, `int month()`, `int day()` | `datetime.date` |
| `string` | `T()`, `static T from_string(std::string_view or const std::string&)`, `std::string to_string()` | `str` |
| `real` | `T()`, `T(double)`, `double value()` | `float` |

`ymd` refuses a `datetime.datetime` argument (`TypeError`), because its time would be lost;
pass `x.date()`. In Python it also accepts a number, as an Excel date. If the C++ class has an `hour()`, the build warns that a time of day is
dropped when C++ returns the value.

If the class also has `bool invalid() const`, an invalid value maps to `None`. Missing
members fail the build and are listed. Plugins can add kinds through
`xsigma_bind.value_kinds`.

## Rules the build enforces

1. Private and protected members are never bound. The exception: an `EXTENSIBLE` class
   keeps its protected constructors and all virtual methods, so script subclasses can
   construct the class and override every virtual.
2. A bound member whose type is not built-in, a supported standard type (`std::string`,
   `std::string_view`, `std::vector`, `std::optional`, `std::span`, `std::map`,
   `std::pair`/`std::tuple`, `std::function`, `std::shared_ptr`), a `VALUE` type, or an
   exposed (or imported) class or enum fails the build. The error names the annotation
   to add.
3. An `auto` return type fails; declare the concrete type, or `HIDE` the member.
4. Classes that are not `VALUE` types are handles, shared through `std::shared_ptr`
   (`ptr_const<T>` / `ptr_mutable<T>`).
5. Exposed public base classes stay base classes in every language. The public members
   of an unexposed public base are copied into the derived class.
6. Inheriting the same method name from two bases fails unless the class resolves it
   with `using Base::name;`, `NAME(...)` or `HIDE`.
7. A non-virtual diamond whose shared base is exposed fails. Inherit that base virtually.
8. Default arguments are rewritten with fully qualified names. A default that can't be
   named from generated code (a macro, a template parameter, a private member) is kept
   in C++: Python gets one overload per arity and C++ applies the default.

9. A static `register_x(key, …)` that can keep an object implemented in a script (an
   `EXTENSIBLE` class or a `std::function`) needs a matching `unregister_x(key)`. Without
   it the process crashes when the interpreter exits with the object still registered.

Only headers that use `<PREFIX>_EXPOSE`, directly or through a macro of the library, are
parsed, with whatever they include. Back-end headers that can't be compiled on every
machine (AVX, CUDA) can stay in the public include directory as long as no annotated
header includes them.

## Naming

- Classes: `snake_case` becomes `PascalCase` (`day_count_fraction` → `DayCountFraction`).
- Enums: `X_enum` becomes `X`, or `XType` when that collides with a class name.
- Python methods keep `snake_case`; Java methods become `camelCase`; Excel names are upper case.
- Data members lose their trailing `_` (`holidays_` → `holidays`).
- Operators map to Python's special methods (`==` → `__eq__`, `+` → `__add__`, unary
  `-` → `__neg__`, `()` → `__call__`). A defaulted `<=>` adds `<`, `<=`, `>` and `>=`.
- `to_string()` provides `__str__` and `__repr__`; `hash()` provides `__hash__`.
- Static `register_x(key, …)` / `unregister_x(key)` pairs are treated as a registry:
  anything Python registers is unregistered at interpreter exit.
