//! Core data model and cross-file name resolution for Codalu.
//!
//! Codalu separates single-file syntax extraction from checkout-wide resolution:
//! 1. Language adapters parse one decoded source file into [`Facts`] — declarations,
//!    use sites, imports, and local type evidence — without knowing how imports resolve.
//! 2. A caller assigns each file a module path and view-specific import links, then
//!    builds a [`resolve::View`] over the whole checkout snapshot.
//!
//! Keeping syntax independent of resolution lets unchanged files share their [`Facts`]
//! across snapshots even when a moved file, edited re-export, or new dependency changes
//! where an import points.
//!
//! Invariants:
//! - All byte spans are half-open ranges (`start..end`) in the same UTF-8 source buffer.
//! - Adapters must keep byte offsets and table indices within `u32`.
//! - This crate performs no filesystem I/O and never executes analyzed code.

use compact_str::CompactString;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use thin_vec::ThinVec;
pub mod jvm;
pub mod resolve;

/// Source language of an indexed file, used by [`resolve::View`] to apply language-specific
/// scoping, call-argument, and dispatch rules without repeatedly inspecting filename suffixes.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Language {
    /// Python source or type stub (`.py`, `.pyi`).
    Python,
    /// TypeScript source or declaration (`.ts`, `.tsx`, `.mts`, `.cts`).
    TypeScript,
    /// JavaScript source (`.js`, `.jsx`, `.mjs`, `.cjs`).
    JavaScript,
    /// Rust source (`.rs`).
    Rust,
    /// Kotlin source or script (`.kt`, `.kts`).
    Kotlin,
    /// Java source (`.java`).
    Java,
    /// C# source (`.cs`).
    CSharp,
    /// C, C++ or CUDA source or header. The three call each other and share headers.
    CFamily,
    /// Structured configuration file (YAML, JSON, TOML, XML, `.ini`, `.cfg`, etc.).
    Config,
    /// Any other file kind without language-specific rules.
    #[default]
    Other,
}

impl Language {
    /// Infer the source language from a normalized checkout-relative file path.
    ///
    /// Args:
    /// - `path`: Checkout-relative file path.
    ///
    /// Returns:
    /// Matching [`Language`] variant based on the path extension.
    pub fn from_path(path: &str) -> Self {
        if path.ends_with(".py") || path.ends_with(".pyi") {
            Self::Python
        } else if path.ends_with(".ts")
            || path.ends_with(".tsx")
            || path.ends_with(".mts")
            || path.ends_with(".cts")
        {
            Self::TypeScript
        } else if path.ends_with(".js")
            || path.ends_with(".jsx")
            || path.ends_with(".mjs")
            || path.ends_with(".cjs")
        {
            Self::JavaScript
        } else if path.ends_with(".rs") {
            Self::Rust
        } else if path.ends_with(".kt") || path.ends_with(".kts") {
            Self::Kotlin
        } else if path.ends_with(".java") {
            Self::Java
        } else if path.ends_with(".cs") {
            Self::CSharp
        } else if path.rsplit_once('.').is_some_and(|(_, ending)| {
            matches!(
                ending,
                "c" | "h"
                    | "cc"
                    | "cpp"
                    | "cxx"
                    | "hh"
                    | "hpp"
                    | "hxx"
                    | "inl"
                    | "ipp"
                    | "cu"
                    | "cuh"
            )
        }) {
            Self::CFamily
        } else if path.ends_with(".yaml")
            || path.ends_with(".yml")
            || path.ends_with(".json")
            || path.ends_with(".toml")
            || path.ends_with(".xml")
            || path.ends_with(".ini")
            || path.ends_with(".cfg")
        {
            Self::Config
        } else {
            Self::Other
        }
    }

    /// Check whether code in this language and in another one call each other without a
    /// binding layer between them.
    ///
    /// Args:
    /// - `other`: The language of the other file.
    ///
    /// Returns:
    /// `Some(true)` for the same language, and for TypeScript with JavaScript and Kotlin with
    /// Java, which share one runtime. `Some(false)` for two different programming languages. `None` when one
    /// of the two is no programming language Codalu reads ([`Language::Config`],
    /// [`Language::Other`]): such a file names code by text and belongs to no runtime.
    pub fn same_runtime(self, other: Self) -> Option<bool> {
        if matches!(self, Self::Config | Self::Other) || matches!(other, Self::Config | Self::Other)
        {
            return None;
        }
        Some(
            self == other || self.is_js_ts() && other.is_js_ts() || self.is_jvm() && other.is_jvm(),
        )
    }

    /// Check whether this file is Python source or a `.pyi` type stub.
    ///
    /// Returns:
    /// `true` for [`Language::Python`].
    pub fn is_python(self) -> bool {
        self == Self::Python
    }

    /// Check whether this file is Rust source.
    ///
    /// Returns:
    /// `true` for [`Language::Rust`].
    pub fn is_rust(self) -> bool {
        self == Self::Rust
    }

    /// Check whether this file is Kotlin source or a Kotlin script.
    ///
    /// Returns:
    /// `true` for [`Language::Kotlin`].
    pub fn is_kotlin(self) -> bool {
        self == Self::Kotlin
    }

    /// Check whether this file is Kotlin or Java source.
    ///
    /// Returns:
    /// `true` for [`Language::Kotlin`] and [`Language::Java`], which see each other's
    /// declarations by package and name.
    pub fn is_jvm(self) -> bool {
        matches!(self, Self::Kotlin | Self::Java)
    }

    /// Check whether the files of this language name the package that their declarations are in,
    /// and see the others of the package without an import.
    ///
    /// Returns:
    /// `true` for [`Language::Kotlin`], [`Language::Java`] and [`Language::CSharp`], whose
    /// namespaces are such packages.
    pub fn has_packages(self) -> bool {
        self.is_jvm() || self == Self::CSharp
    }

    /// Check whether a type of this language belongs to a contract only if it names it.
    ///
    /// A Python class or a TypeScript object can satisfy a protocol it has never heard of,
    /// because it has the right members. A Rust type implements a trait and a Kotlin, Java or
    /// C# class an interface only where the source says so.
    ///
    /// Returns:
    /// `true` for [`Language::Rust`], [`Language::Kotlin`], [`Language::Java`],
    /// [`Language::CSharp`] and [`Language::CFamily`].
    pub fn is_nominal(self) -> bool {
        self.is_rust() || self.is_jvm() || self == Self::CSharp || self.is_c_family()
    }

    /// Check whether this file is C, C++ or CUDA source.
    ///
    /// Returns:
    /// `true` for [`Language::CFamily`].
    pub fn is_c_family(self) -> bool {
        self == Self::CFamily
    }

    /// Check whether this file is TypeScript or JavaScript source.
    ///
    /// Returns:
    /// `true` for [`Language::TypeScript`] or [`Language::JavaScript`].
    pub fn is_js_ts(self) -> bool {
        matches!(self, Self::TypeScript | Self::JavaScript)
    }
}

/// Check whether a top-level Python module name belongs to the Python standard library
/// or `typing_extensions`.
///
/// Shared by dependency discovery in `codalu-cli` and package re-export gap checks in
/// `codalu-core` so both layers agree on which imports need no local stub package.
///
/// Args:
/// - `top`: Leading module segment (before the first `.`).
///
/// Returns:
/// `true` when `top` names a standard-library module or `typing_extensions`.
pub fn is_python_stdlib(top: &str) -> bool {
    matches!(
        top,
        "__future__"
            | "_thread"
            | "abc"
            | "aifc"
            | "annotationlib"
            | "antigravity"
            | "argparse"
            | "array"
            | "ast"
            | "asynchat"
            | "asyncio"
            | "asyncore"
            | "atexit"
            | "audioop"
            | "base64"
            | "bdb"
            | "binascii"
            | "bisect"
            | "builtins"
            | "bz2"
            | "calendar"
            | "cgi"
            | "cgitb"
            | "chunk"
            | "cmath"
            | "cmd"
            | "code"
            | "codecs"
            | "codeop"
            | "collections"
            | "colorsys"
            | "compileall"
            | "compression"
            | "concurrent"
            | "configparser"
            | "contextlib"
            | "contextvars"
            | "copy"
            | "copyreg"
            | "cProfile"
            | "crypt"
            | "csv"
            | "ctypes"
            | "curses"
            | "dataclasses"
            | "datetime"
            | "dbm"
            | "decimal"
            | "difflib"
            | "dis"
            | "distutils"
            | "doctest"
            | "email"
            | "encodings"
            | "ensurepip"
            | "enum"
            | "errno"
            | "faulthandler"
            | "fcntl"
            | "filecmp"
            | "fileinput"
            | "fnmatch"
            | "fractions"
            | "ftplib"
            | "functools"
            | "gc"
            | "genericpath"
            | "getopt"
            | "getpass"
            | "gettext"
            | "glob"
            | "graphlib"
            | "grp"
            | "gzip"
            | "hashlib"
            | "heapq"
            | "hmac"
            | "html"
            | "http"
            | "idlelib"
            | "imaplib"
            | "imghdr"
            | "imp"
            | "importlib"
            | "inspect"
            | "io"
            | "ipaddress"
            | "itertools"
            | "json"
            | "keyword"
            | "lib2to3"
            | "linecache"
            | "locale"
            | "logging"
            | "lzma"
            | "mailbox"
            | "mailcap"
            | "marshal"
            | "math"
            | "mimetypes"
            | "mmap"
            | "modulefinder"
            | "msilib"
            | "msvcrt"
            | "multiprocessing"
            | "netrc"
            | "nis"
            | "nntplib"
            | "nt"
            | "ntpath"
            | "nturl2path"
            | "numbers"
            | "opcode"
            | "operator"
            | "optparse"
            | "os"
            | "ossaudiodev"
            | "pathlib"
            | "pdb"
            | "pickle"
            | "pickletools"
            | "pipes"
            | "pkgutil"
            | "platform"
            | "plistlib"
            | "poplib"
            | "posix"
            | "posixpath"
            | "pprint"
            | "profile"
            | "pstats"
            | "pty"
            | "pwd"
            | "py_compile"
            | "pyclbr"
            | "pydoc"
            | "pydoc_data"
            | "pyexpat"
            | "queue"
            | "quopri"
            | "random"
            | "re"
            | "readline"
            | "reprlib"
            | "resource"
            | "rlcompleter"
            | "runpy"
            | "sched"
            | "secrets"
            | "select"
            | "selectors"
            | "shelve"
            | "shlex"
            | "shutil"
            | "signal"
            | "site"
            | "smtpd"
            | "smtplib"
            | "sndhdr"
            | "socket"
            | "socketserver"
            | "spwd"
            | "sqlite3"
            | "sre_compile"
            | "sre_constants"
            | "sre_parse"
            | "ssl"
            | "stat"
            | "statistics"
            | "string"
            | "stringprep"
            | "struct"
            | "subprocess"
            | "sunau"
            | "symtable"
            | "sys"
            | "sysconfig"
            | "syslog"
            | "tabnanny"
            | "tarfile"
            | "telnetlib"
            | "tempfile"
            | "termios"
            | "test"
            | "textwrap"
            | "this"
            | "threading"
            | "time"
            | "timeit"
            | "tkinter"
            | "token"
            | "tokenize"
            | "tomllib"
            | "trace"
            | "traceback"
            | "tracemalloc"
            | "tty"
            | "turtle"
            | "turtledemo"
            | "types"
            | "typing"
            | "typing_extensions"
            | "unicodedata"
            | "unittest"
            | "urllib"
            | "uu"
            | "uuid"
            | "venv"
            | "warnings"
            | "wave"
            | "weakref"
            | "webbrowser"
            | "winreg"
            | "winsound"
            | "wsgiref"
            | "xdrlib"
            | "xml"
            | "xmlrpc"
            | "zipapp"
            | "zipfile"
            | "zipimport"
            | "zlib"
            | "zoneinfo"
    )
}

/// Map a Python data-model dunder method name to its language-wide convention ID when
/// Python's own data model replaces per-caller review (comparison, arithmetic, hashing,
/// iteration, formatting, copying, pickling, finalization, container indexing).
///
/// Open-ended hooks (`__init__`, `__new__`, `__call__`, `__enter__`/`__exit__`,
/// `__aenter__`/`__aexit__`, `__await__`, and attribute-access hooks `__getattr__`,
/// `__getattribute__`, `__setattr__`, `__delattr__`) are deliberately excluded because
/// their behavior is class-specific and their callers must still be surfaced.
///
/// Shared by `codalu-python` and `codalu-rust` (PyO3 `#[pymethods]`) so both emit the
/// exact same convention contracts.
///
/// Args:
/// - `name`: Unqualified Python method name (for example `"__iter__"` or `"__repr__"`).
///
/// Returns:
/// `Some("convention.<name>")` for a recognized Python data-model hook, or `None`.
pub fn python_magic_convention(name: &str) -> Option<String> {
    let known = matches!(
        name,
        "__str__"
            | "__repr__"
            | "__format__"
            | "__bytes__"
            | "__bool__"
            | "__len__"
            | "__length_hint__"
            | "__hash__"
            | "__eq__"
            | "__ne__"
            | "__lt__"
            | "__le__"
            | "__gt__"
            | "__ge__"
            | "__iter__"
            | "__next__"
            | "__reversed__"
            | "__aiter__"
            | "__anext__"
            | "__contains__"
            | "__getitem__"
            | "__setitem__"
            | "__delitem__"
            | "__missing__"
            | "__add__"
            | "__radd__"
            | "__iadd__"
            | "__sub__"
            | "__rsub__"
            | "__isub__"
            | "__mul__"
            | "__rmul__"
            | "__imul__"
            | "__matmul__"
            | "__rmatmul__"
            | "__imatmul__"
            | "__truediv__"
            | "__rtruediv__"
            | "__itruediv__"
            | "__floordiv__"
            | "__rfloordiv__"
            | "__ifloordiv__"
            | "__mod__"
            | "__rmod__"
            | "__imod__"
            | "__divmod__"
            | "__rdivmod__"
            | "__pow__"
            | "__rpow__"
            | "__ipow__"
            | "__lshift__"
            | "__rlshift__"
            | "__ilshift__"
            | "__rshift__"
            | "__rrshift__"
            | "__irshift__"
            | "__and__"
            | "__rand__"
            | "__iand__"
            | "__xor__"
            | "__rxor__"
            | "__ixor__"
            | "__or__"
            | "__ror__"
            | "__ior__"
            | "__neg__"
            | "__pos__"
            | "__abs__"
            | "__invert__"
            | "__complex__"
            | "__int__"
            | "__float__"
            | "__index__"
            | "__round__"
            | "__trunc__"
            | "__floor__"
            | "__ceil__"
            | "__fspath__"
            | "__copy__"
            | "__deepcopy__"
            | "__reduce__"
            | "__reduce_ex__"
            | "__getstate__"
            | "__setstate__"
            | "__sizeof__"
            | "__del__"
    );
    known.then(|| format!("convention.{name}"))
}

/// Compute a content-addressed identifier for raw bytes, independent of file path.
///
/// Args:
/// - `bytes`: Exact byte sequence to hash, including any BOM or encoding declaration.
///
/// Returns:
/// Lower-case 64-character hexadecimal BLAKE3 digest.
pub fn digest(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}

/// Relaxed callable signature used for structural protocol matching.
///
/// Deliberately omits parameter and return types so language adapters can reject
/// clear arity and keyword-argument mismatches without implementing full subtyping.
#[derive(Default, Debug, Clone, PartialEq, Eq)]
pub struct CallShape {
    /// Minimum required positional arguments, excluding implicit `self`/`cls`.
    pub min_pos: u32,
    /// Maximum positional arguments accepted, or `None` when variadic (`*args`) or unchecked.
    pub max_pos: Option<u32>,
    /// Parameter names that callers may pass by keyword (both positional-or-keyword and keyword-only).
    pub kw_names: Vec<String>,
    /// Keyword-only parameter names declared by this callable.
    pub kw_only_names: Vec<String>,
    /// Keyword-only parameter names that have no default and must be supplied by callers.
    pub required_kw: Vec<String>,
    /// True when the callable accepts arbitrary `**kwargs`.
    pub has_kwargs: bool,
}

impl CallShape {
    /// Decide whether `implementation` is structurally compatible with a protocol's `decl`
    /// under relaxed arity and keyword rules.
    ///
    /// This check intentionally errs on the permissive side to avoid hiding real protocol
    /// candidates:
    /// - Rejects when `implementation` requires more positional arguments than `decl`
    ///   (allowing required keyword-only parameters in `decl` that `implementation` accepts
    ///   as positional-or-keyword parameters to count toward `implementation`'s required
    ///   positional slots).
    /// - Rejects when both specify a finite `max_pos` and `implementation` accepts fewer;
    ///   if either side has `max_pos == None` (variadic or unchecked), no upper bound is enforced.
    /// - Unless `implementation.has_kwargs`, requires every name in `decl.kw_only_names` to
    ///   appear in `implementation.kw_names` (positional-or-keyword parameters may be renamed).
    /// - Unless `decl.has_kwargs`, requires every name in `implementation.required_kw` to
    ///   appear in `decl.kw_names` (without checking whether `decl` made that keyword required).
    ///
    /// Args:
    /// - `decl`: Signature required by the protocol method.
    /// - `implementation`: Signature provided by the candidate class method.
    ///
    /// Returns:
    /// True when `implementation` passes these relaxed compatibility checks against `decl`.
    pub fn matches_protocol(decl: &Self, implementation: &Self) -> bool {
        let supplied_by_kw = decl
            .required_kw
            .iter()
            .filter(|kw| {
                implementation.kw_names.contains(kw) && !implementation.kw_only_names.contains(kw)
            })
            .count() as u32;
        if implementation.min_pos > decl.min_pos + supplied_by_kw {
            return false;
        }
        if let (Some(dmax), Some(imax)) = (decl.max_pos, implementation.max_pos)
            && imax < dmax
        {
            return false;
        }
        if !implementation.has_kwargs {
            for kw in &decl.kw_only_names {
                if !implementation.kw_names.contains(kw) {
                    return false;
                }
            }
        }
        if !decl.has_kwargs {
            for kw in &implementation.required_kw {
                if !decl.kw_names.contains(kw) {
                    return false;
                }
            }
        }
        true
    }
}

/// One reviewable declaration inside a source file (module, class, function, method, or accessor).
///
/// Names are file-local and include enclosing lexical parents separated by `.`
/// (for example `Circle.draw`); the top-level module unit uses the empty string `""`.
/// Missing syntax leaves fields empty, so an empty `signature` or `params` does not
/// imply a zero-argument callable.
#[derive(Default, Debug, Serialize, Clone)]
pub struct Unit {
    /// File-local lexical name, with a `#2`, `#3`, ... suffix assigned by [`Facts::define`]
    /// for non-overload duplicate declarations.
    pub name: String,
    /// Adapter-supplied declaration kind such as `"module"`, `"class"`, `"function"`,
    /// `"method"`, `"get"`, `"set"`, or `"delete"`.
    pub kind: &'static str,
    /// First byte offset of the declaration in UTF-8 source, including attached decorators
    /// and (for merged overload sets) earlier overload signatures.
    pub start: u32,
    /// Exclusive end byte offset of the declaration in UTF-8 source.
    pub end: u32,
    /// Declaration header extracted by the adapter, without the body.
    pub signature: String,
    /// Documentation comment or docstring attached to this declaration, with markup retained.
    pub doc: String,
    /// Written base classes, implemented interfaces, or traits in declaration order.
    pub bases: Vec<String>,
    /// Declared return type spelling before applying any decorator or wrapper.
    pub returns: String,
    /// Language-wide contract name (e.g. iteration or equality) checked once per
    /// implementation rather than at every call site.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub convention: Option<String>,
    /// `(name, type_spelling)` pairs in declaration order. An unannotated parameter has an empty type.
    pub params: Vec<(String, String)>,
    /// Minimum and maximum argument counts for a bound invocation, used to filter indirect
    /// Python constructor calls. Absent for variadic or wrapped signatures, or when unknown.
    #[serde(skip)]
    pub bound_arity: Option<(u32, u32)>,
    /// Relaxed call signature for structural protocol matching. Absent when a decorator,
    /// overload set, or syntax limitation makes the accepted arguments uncertain.
    #[serde(skip)]
    pub call_shape: Option<CallShape>,
    /// Written decorator spellings in source order. Unrecognized wrappers invalidate `returns`.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub decorators: Vec<String>,
    /// Earlier overload signatures merged into this declaration by [`Facts::define`], in source order.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub overloads: Vec<Unit>,
    /// True if this unit is an overload stub that the immediately following same-name
    /// definition should absorb in [`Facts::define`].
    #[serde(skip)]
    pub overload: bool,
    /// True for an optional interface or object-type member (`foo?: T` / `foo?(): void`)
    /// that is not required for structural protocol conformance.
    #[serde(skip)]
    pub optional: bool,
    /// True when this member belongs only to the class/constructor namespace and is not
    /// callable on instances (such as JS/TS `static` methods and `static get`/`set` accessors).
    /// Python `@staticmethod` remains instance-callable and leaves this `false`.
    #[serde(skip)]
    pub is_static: bool,
    /// True when this declaration is a Rust `trait` item (as opposed to a struct or enum),
    /// extracted directly from the AST rather than parsed back out of `signature`.
    #[serde(skip)]
    pub is_trait: bool,
    /// True when the declaration may be reachable from outside the scope it is written in
    /// without any use of its name there: a Python `global` or `nonlocal` binds it in another
    /// scope, or a Rust attribute macro may get hold of the item. The Rust adapter doesn't tell
    /// attribute macros from built-in attributes, so any attribute except `doc` sets the flag.
    #[serde(skip)]
    pub leaves_scope: bool,
    /// Explicit Python metaclass expression (`class C(metaclass=Meta):`) extracted from the AST.
    #[serde(skip)]
    pub metaclass: Option<String>,
    /// Parts that only some languages declare, see [`Declared`].
    #[serde(skip)]
    pub declared: Declared,
    /// Own-text BLAKE3 digest after [`Facts::finish`]. Covers `doc`, the unit's own source
    /// bytes, and direct children's names (excluding child bodies) so editing a method body
    /// does not mark its enclosing class as changed. Before [`Facts::finish`], holds the
    /// raw-span digest for ordinary units (or empty on newly merged overloads).
    pub hash: String,
}

/// Parts of a declaration that only some languages have: those of a file with
/// [`Facts::scoping`], and `is_abstract` and `file_private` also in C, C++ and CUDA.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Declared {
    /// Type an extension function or property is called on: `Money` for
    /// `fun Money.format()`. `None` for every other declaration.
    pub receiver: Option<String>,
    /// Deferred expression (without the leading `=`) whose value the unit returns, if the source
    /// writes no return type: `clock.now()` for `fun now() = clock.now()`.
    pub returned: Option<String>,
    /// True if the source says that the member overrides an inherited one.
    pub overrides: bool,
    /// True for a member without a body or a value, which another class has to supply. In C, C++
    /// and CUDA true for every declaration of a function without its body.
    pub is_abstract: bool,
    /// True for a class whose only instance goes by the class's name.
    pub is_object: bool,
    /// True for an entry of an enum. For the compiler its value has the enum's type.
    pub is_entry: bool,
    /// True for an interface whose nested classes are not inherited by those that implement it.
    /// That is so in Kotlin and C#, and not in Java.
    pub is_interface: bool,
    /// True for a declaration that another one of the same qualified name implements, in a
    /// file for another platform (`expect`).
    pub expected: bool,
    /// True for such an implementation (`actual`).
    pub actual: bool,
    /// True for a class that code outside the indexed files may derive from.
    pub open: bool,
    /// True for a top-level declaration that only its own file can use.
    pub file_private: bool,
    /// True for a member that no subclass overrides, although it can have one of the same name:
    /// a Java or C# method that is `private` or `static`.
    pub is_fixed: bool,
    /// Which code can name the member, in a language where that decides between overloads.
    pub visibility: Visibility,
    /// Number of type parameters of a class or method, in a language where two that differ only
    /// in it are different ones (C#).
    pub arity: usize,
    /// True for a generic method whose call has to write the type arguments, because no parameter
    /// shows them: `T Load<T>(string name)` in C#.
    pub needs_types: bool,
    /// True for one part of a class that can have others, also in other files (`partial` in C#).
    pub is_partial: bool,
    /// Name under which Kotlin code reads or writes this method like a property: `title` for
    /// the `getTitle()` of a Java class.
    pub property: Option<String>,
    /// True if calling an instance like a function runs this method.
    pub runs_on_call: bool,
}

/// Which code can name a member of a class.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Visibility {
    /// Any code. Also the value of everything for which an adapter does not say more.
    #[default]
    Anywhere,
    /// Code of the same Java package or C# assembly.
    Package,
    /// The class and its subclasses. In Java the package too.
    Subclasses,
    /// Code of the same C# assembly, and the class's subclasses anywhere: `protected internal`.
    PackageOrSubclasses,
    /// The class, with the classes around it in Java.
    Class,
    /// Nobody through the class, only through the interface that the C# member names:
    /// `IEnumerator IEnumerable.GetEnumerator()`.
    Interface,
}

/// What a function of the standard library does with a function literal and what it returns.
///
/// Each part is a type in which these words stand for the types of a call's parts:
///
/// | Word | Stands for |
/// |---|---|
/// | `$subject` | the value the function is called on, or without one its first argument |
/// | `$item`, `$key`, `$value` | one item of the subject, and the two parts of an item that is a pair |
/// | `$first`, `$second` | the two parts of the subject itself |
/// | `$at` | what an index into the subject gives |
/// | `$argument` | the first argument |
/// | `$types` | the type arguments, or `?` without them |
/// | `$elements` | the type argument, or without one the arguments |
/// | `$result` | what the function literal returns |
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LibraryCall {
    /// `this` inside a function literal passed to it; `None` if the literal has none of its own.
    pub this: Option<&'static str>,
    /// First parameter of the function literal; `None` if it has none.
    pub parameter: Option<&'static str>,
    /// What the call returns.
    pub returns: &'static str,
}

/// Where a function literal is used, for [`Scoping::literals`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FunctionLiteral {
    /// Whole call without its arguments, as a lookup expression in the scope around the literal.
    /// Empty for a literal that is no argument.
    pub callee: String,
    /// Arguments of that call, the literal included.
    pub args: Vec<String>,
    /// Declared type of the variable or parameter that a literal without a call is given to,
    /// as written; empty without one.
    pub expected: String,
    /// Number of its parameters; 1 for the one that Kotlin calls `it`.
    pub parameters: usize,
    /// Deferred expression that the literal returns, in its own scope.
    pub result: String,
}

/// How bare names and member calls work in a file whose language has packages, overloads,
/// implicit receivers and extension functions.
///
/// In such a language `save(x)` can be a method of the class around it or of one of its base
/// classes, a function of another file of the same package, or a member of the object that a
/// surrounding function literal works on. The rules are in [`resolve`]'s module `scoping`.
#[derive(Debug)]
pub struct Scoping {
    /// Package of the file's top-level names; empty for the unnamed package. Several files
    /// can share it and see each other's names without an import.
    pub package: String,
    /// Packages inside `package` that the file declares names in, relative to it. A unit of such a
    /// package has the package at the start of its file-local name.
    pub inner_packages: BTreeSet<String>,
    /// Imports that every file of the project gets (`global using` in C#), as raw destinations.
    pub shared_imports: Vec<String>,
    /// File-local class name to the file-local name of the object whose members the class's
    /// name gives access to (a companion object).
    pub companions: BTreeMap<String, String>,
    /// File-local class name to the types whose members the class forwards to another object
    /// (`class Cache(m: Store) : Store by m`).
    pub delegates: BTreeMap<String, Vec<String>>,
    /// File-local name of a member the compiler writes to the unit it is made from: the
    /// `copy` of a data class to its constructor.
    pub generated: BTreeMap<String, String>,
    /// Scope of a function literal to the place it is used at.
    pub literals: BTreeMap<String, FunctionLiteral>,
    /// Looks up a function of the standard library by the resolved type it is called on, `?`
    /// without a known one, and its bare name. Its answer counts only where no indexed
    /// declaration has that name.
    pub library: fn(&str, &str) -> Option<LibraryCall>,
    /// Looks up the type of a property of the standard library by the resolved type of its object
    /// and its bare name, with the words of [`LibraryCall`].
    pub library_property: fn(&str, &str) -> Option<&'static str>,
    /// Looks up a library type that a function literal can be given for, by its bare name and the
    /// number of its type arguments: an interface with one method, or a delegate. Gives the
    /// function type, in which `$0` is the first type argument.
    pub function_type: fn(&str, usize) -> Option<String>,
    /// Looks up the package of a library type that every file sees without an import.
    pub implicit_package: fn(&str) -> Option<&'static str>,
    /// Lists the bare names of everything that a library type derives from. `None` for a type
    /// that is not known. The top type is left out.
    pub supertypes: fn(&str) -> Option<&'static [&'static str]>,
    /// Says whether a library type is one that no class can derive from, such as a number.
    pub is_final: fn(&str) -> bool,
    /// Says whether a library type belongs to the platform, which knows nothing of any project, so
    /// that nothing in it derives from a class of the project.
    pub is_platform_type: fn(&str) -> bool,
    /// True if a call means the nearest function of its name whatever its arguments are, as in Java
    /// and C#. A function literal then has no `this` of its own. In Kotlin a call whose arguments
    /// don't fit goes on outwards.
    pub nearest_call: bool,
    /// True if functions and variables have separate names, as in Java: `save()` never calls a
    /// variable.
    pub separate_names: bool,
}

impl Scoping {
    /// Compare what other files can see. The function literals are left out, because they are
    /// only read when a place inside them is looked up.
    ///
    /// Args:
    /// - `other`: The same file's scoping in another version.
    ///
    /// Returns:
    /// `true` if every other table is the same.
    pub fn same_interface(&self, other: &Self) -> bool {
        self.package == other.package
            && self.companions == other.companions
            && self.delegates == other.delegates
            && self.generated == other.generated
            && self.inner_packages == other.inner_packages
            && self.shared_imports == other.shared_imports
    }
}

/// An annotated class field that may become a parameter of a generated constructor
/// (such as Python `@dataclass`).
///
/// Adapters record these fields for every decorated class, whatever the decorator, because
/// resolving whether a class decorator is actually `dataclasses.dataclass` requires linking
/// cross-file imports in a [`resolve::View`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConstructorField {
    /// Field name, matching the generated keyword parameter and subclass overrides.
    pub name: String,
    /// Type annotation as written, preserving `InitVar`, `ClassVar`, or `KW_ONLY` markers.
    pub annotation: String,
    /// False when explicitly excluded from the generated constructor (e.g. `field(init=False)`).
    pub init: bool,
    /// Explicit per-field keyword-only flag, or `None` to inherit the class or `KW_ONLY` default.
    pub keyword_only: Option<bool>,
}

/// Lexical scope index within a file's [`Facts`].
///
/// Expressions such as lambdas and comprehensions can introduce local bindings without
/// becoming reviewable [`Unit`] declarations of their own, so they use [`Scope::Local`].
#[derive(Debug, PartialEq, Eq, Copy, Clone)]
pub enum Scope {
    /// Enclosing declaration scope, indexing into [`Facts::units`].
    Unit(u32),
    /// Synthetic expression scope (e.g. a lambda), indexing into [`Facts::local_scopes`].
    Local(u32),
}

/// What a local scope belongs to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LocalKind {
    /// The body of an anonymous function: a lambda, an arrow function, a closure. A name declared
    /// anywhere inside is not visible outside.
    Function,
    /// Everything else, such as a block, a loop, a `match` arm or an anonymous class. In
    /// JavaScript outside strict mode a function declared in a block is visible after it.
    Block,
}

/// A lexical scope that is no reviewable [`Unit`].
#[derive(Debug)]
pub struct LocalScope {
    /// File-local name, unique in the file: the name of the scope around it and
    /// `<local@LABEL>` ([`Facts::local_scope`]).
    pub name: String,
    /// What it belongs to.
    pub kind: LocalKind,
}

/// Syntactic namespace constraint on the qualifier before a member name.
///
/// Languages like Rust separate `mod::item` paths from `value.method()` calls in syntax;
/// Python and JavaScript use `.` for both and leave disambiguation to lookup.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Access {
    /// Syntax does not distinguish a module/type namespace from a value receiver (e.g. `a.b`).
    Unspecified,
    /// Explicit module or type path, such as Rust `codec::encode`. Never dispatches on a local value.
    Path,
    /// Explicit value method call, such as Rust `codec.encode()`. Never resolves to a free function.
    Method,
    /// Explicit construction, such as JavaScript `new Encoder()`. In a language that writes it, a
    /// call without it never constructs a class.
    New,
}

/// Kind of use site recorded by an adapter or refined during resolution.
///
/// The kind describes *how* a site interacts with its target, separate from *whether*
/// resolution proved it reaches the target (for example, both a `Call` and a `Reference`
/// can reach a function).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SiteKind {
    /// Direct or indirect call expression before constructor or callback refinement.
    Call,
    /// Class instantiation, refined from `Call` during resolution when the callee is a class or constructor.
    Construct,
    /// Value referenced without calling it directly (for example, passed as a callback).
    Reference,
    /// Bare name acting as the receiver of a separate member operation; reported as `Reference` in impact rows.
    Receiver,
    /// Attribute or member read, which may invoke a property getter.
    Read,
    /// Attribute or member assignment, which may invoke a property setter.
    Write,
    /// Attribute or member deletion, which may invoke a property deleter.
    Delete,
    /// Decorator applied to a declaration.
    Decorate,
    /// Import or re-export statement that can load or execute a module.
    Import,
    /// Aliased import retained for reverse lookup; reported as `Import` when it directly hits a target.
    Alias,
    /// Implicit invocation established by language or library rules (e.g. dataclass `__post_init__`).
    Implicit,
    /// Assignment to a type-annotated slot; feeds protocol hand-over analysis rather than direct impact rows.
    Assign,
    /// Return statement in a type-annotated function; feeds protocol hand-over analysis rather than direct impact rows.
    Return,
    /// Concrete class selected for a protocol or open contract, emitted on request or for undocumented declarations.
    Select,
    /// Witness kind for a direct typed hand-over of a concrete value to a protocol slot.
    HandOver,
    /// Qualified symbol name written inside a string literal or configuration file.
    NameInText,
    /// Source file path referenced from a configuration file (may exercise only part of the file).
    SourcePath,
    /// Rust macro (`include!`, `include_str!`, `include_bytes!`) that embeds another file.
    Include,
    /// Literal name used in a dynamic lookup (e.g. `getattr(obj, "foo")` or a config key).
    Lookup,
    /// Identifier harvested from a file that failed to parse, or from a part of a C# file that
    /// was not parsed; in a configuration file also a whole dotted name.
    Text,
    /// Name of a function where it is declared or defined, for a language in which one function
    /// can have several declarations.
    Declaration,
    /// Identifier inside unexpanded Rust macro input or in the text of a C, C++ or CUDA macro,
    /// where tokens alone cannot establish dispatch, or a path named by a `#[serde(...)]` option.
    Macro,
}

/// One candidate use site inside a file.
///
/// Resolution is deferred to [`resolve::View`], so the same `Site` can resolve to
/// different targets across checkout snapshots or remain unknown.
#[derive(Debug, PartialEq)]
pub struct Site {
    /// Index into [`Facts::units`] of the reviewable unit that owns this use.
    pub owner: usize,
    /// Lexical scope where name lookup begins (may be a nested class body or lambda inside `owner`).
    pub scope: Scope,
    /// Syntactic namespace constraint, when the language distinguishes paths from method calls.
    pub access: Access,
    /// First UTF-8 byte offset of the expression or token providing evidence.
    pub start: u32,
    /// Exclusive end UTF-8 byte offset of that expression or token.
    pub end: u32,
    /// Operation represented by this site (call, read, write, import, text fallback, etc.).
    pub kind: SiteKind,
    /// Lookup expression, possibly normalized by the adapter (for example `::` normalized to `.`).
    pub expr: CompactString,
    /// Kind-specific payload in source order:
    /// - `Call`: written argument expressions.
    /// - `Assign` / `Return`: `args[0]` is the expected slot type.
    /// - `Include`: `args[0]` is the Rust include macro name (e.g. `include_str`).
    /// - `Macro`: optional `args[0]` is the attribute and option that named the path
    ///   (e.g. `serde(with)`).
    /// - `NameInText` / `Lookup` / `SourcePath`: optional `args[0]` is the configuration
    ///   `key_path`, and `args[1..]` are any associated arguments.
    pub args: ThinVec<CompactString>,
    /// Explicit trait path for Rust UFCS calls (`<Type as Trait>::method`). For C# the number of
    /// type arguments that are written, `2` for `Load<Key, Item>(key)`.
    pub qualifier: Option<CompactString>,
}

/// File-local diagnostics that a language adapter can emit before cross-file resolution.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LintKind {
    /// A named function or method is missing a required parameter or return type annotation.
    Boundary,
    /// A computed property or dynamic attribute lookup cannot be found by searching a static spelling.
    DynamicLookup,
}

/// How Python callers can interact with a symbol exported by a native extension (such as PyO3).
///
/// A matching spelling in Python never proves the extension module was actually loaded;
/// it only flags a candidate for review.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PythonOperation {
    /// A class exported to Python that may be imported, referenced, or instantiated.
    Class,
    /// A free function, bound method, or static/associated function.
    Callable,
    /// A constructor (such as PyO3 `#[new]`) invoked when calling the class.
    Constructor,
    /// A property getter invoked by reading the attribute.
    Getter,
    /// A property setter invoked by assigning to the attribute.
    Setter,
}

/// A Python-visible symbol declared by a native binding library (e.g. PyO3 in Rust).
///
/// The binding library name is retained so reviewers can verify how the symbol is
/// registered into the Python module.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PythonExport {
    /// Binding library whose source convention produced this export (for example `"pyo3"`).
    pub library: &'static str,
    /// Exported Python identifier, including any explicit rename. Constructors initially
    /// carry the local class name and are reconciled across files when building a [`resolve::View`].
    pub name: String,
    /// Kind of Python operations that can invoke this export.
    pub operation: PythonOperation,
}

/// An out-of-line implementation block (such as Rust `impl Type` or `impl Trait for Type`).
///
/// Receiver and trait paths are kept raw until [`resolve::View`] links the file's imports.
/// Even a block with no methods matters because it can attach a trait's default methods
/// and supertrait obligations to the receiver type.
#[derive(Debug, Eq, PartialEq)]
pub struct ImplBlock {
    /// File-local lexical scope containing the `impl` block.
    pub scope: String,
    /// Unresolved receiver type path as written in source.
    pub receiver: String,
    /// Unresolved trait path, or `None` for an inherent `impl` block.
    pub contract: Option<String>,
    /// Indices into [`Facts::units`] for the methods defined inside this block.
    pub methods: Vec<usize>,
    /// Unresolved trait bounds for a blanket `impl<T: Bound> Trait for T`, empty when the
    /// `impl` covers every type; `None` for concrete impls.
    pub blanket_bounds: Option<Vec<String>>,
}

/// Syntax and file-local symbol tables extracted from one decoded source file.
///
/// All keys for local declarations are relative to this file (omitting the module path)
/// so the same `Facts` can be reused across checkouts or module renames. Keep all fields
/// of a `Facts` together because `uses`, `sites`, `indexed_calls`, `guards`, and `impl_blocks`
/// refer to `units`, `sites`, and `local_scopes` by index.
#[derive(Debug, Default)]
pub struct Facts {
    /// Byte offsets of every `\n` byte in ascending order. Counting entries strictly before
    /// an offset yields its zero-based line number.
    pub newlines: Vec<u32>,
    /// Reverse lookup index from a site's search key — the final identifier via [`resolve::last`],
    /// or the basename after `/` for [`SiteKind::SourcePath`] and [`SiteKind::Include`] — to
    /// indices into `sites`, in insertion order. A Python call through a subscript (see
    /// `indexed_calls`) is also indexed under the last name of the subscripted expression.
    pub uses: std::collections::HashMap<CompactString, ThinVec<u32>>,
    /// Declared review units: the module itself at index 0, followed by declarations in
    /// pre-order (each parent before its children).
    pub units: Vec<Unit>,
    /// All candidate use sites in source extraction order, including implicit operations,
    /// typed assignments/returns, and parse-failure text fallbacks.
    pub sites: Vec<Site>,
    /// Non-unit scopes (a lambda, a block with its own names), indexed by [`Scope::Local`].
    pub local_scopes: Vec<LocalScope>,
    /// How many local scopes have a name so far, for [`Facts::local_scope`] to keep names apart.
    /// Emptied by [`Facts::finish`].
    scope_names: std::collections::HashMap<String, u32>,
    /// Scoped imported name to its raw destination before linking. An empty destination
    /// marks an ambiguous binding whose candidates live in `alternatives`; `"*"` marks a
    /// wildcard import.
    pub imports: BTreeMap<String, String>,
    /// JavaScript/TypeScript import binding name to `(module_specifier, export_name)`,
    /// resolved against `tsconfig`/package layout when building a view.
    pub specifiers: BTreeMap<String, (String, String)>,
    /// JavaScript/TypeScript named re-exports (`export { a as b } from "./m"`,
    /// `export * as ns from "./m"`), mapping `exported_name -> (module_specifier, original_name)`
    /// without mixing re-exports into local lexical import bindings.
    pub reexports: BTreeMap<String, (String, String)>,
    /// CommonJS or TypeScript `export =` single-value module export (`module.exports = val`),
    /// storing the file-local unit, value, or import spelling exported as the module value.
    pub cjs_export: Option<String>,
    /// Out-of-line Rust child module declarations (`mod foo;` without an inline body),
    /// used by layout linking to build the real module tree instead of guessing from call sites.
    pub submodules: BTreeSet<String>,
    /// Names a JavaScript/TypeScript file exports, including `default`, CommonJS exports and
    /// named re-exports. Empty for other languages: Python's `__all__` is not read.
    pub exports: BTreeSet<String>,
    /// File-local declaration name to its native-to-Python export metadata.
    pub python_exports: BTreeMap<String, PythonExport>,
    /// File-local method name to an external trait/contract name that callers must also review.
    pub external_contracts: BTreeMap<String, String>,
    /// Out-of-line implementation blocks (e.g. Rust `impl`) linked after imports resolve.
    pub impl_blocks: Vec<ImplBlock>,
    /// File-local method unit name to `(enclosing_scope, raw_trait_path)` from `impl Trait for Type`.
    /// Storing `enclosing_scope` explicitly allows non-path receiver types without relying on
    /// `parent(parent(local_method))`.
    pub impl_traits: BTreeMap<String, (String, String)>,
    /// Raw module specifiers from wildcard re-exports (`export * from ...`) in source order.
    pub export_all: Vec<String>,
    /// Candidate raw destinations for imports that received conflicting bindings in `imports`.
    pub alternatives: BTreeMap<String, Vec<String>>,
    /// Simple assignments (`alias = target`) that may forward a symbol across branches.
    pub value_aliases: BTreeMap<String, Vec<String>>,
    /// `(class_local_name, decorator_spelling)` to keyword argument spellings. An empty key
    /// `""` records that the decorator received `**kwargs` (making options non-definite).
    pub decorator_keywords: BTreeMap<(String, String), BTreeMap<String, String>>,
    /// Annotated fields of decorated classes in source order, used to synthesize constructor
    /// parameter slots once a decorator resolves to `dataclasses.dataclass`.
    pub constructor_fields: BTreeMap<String, Vec<ConstructorField>>,
    /// Module-level dictionary/table literals mapping a table name to `(key, callback_expr)`
    /// entries. Mutations can still change entries at runtime, so calls stay `unknown`.
    pub callback_tables: BTreeMap<String, Vec<(String, String)>>,
    /// Subscript calls `table[k](...)`, storing `(site_index, table_expr)` in ascending
    /// `site_index` order (relied on by binary search in [`resolve::View::callees`]).
    pub indexed_calls: Vec<(usize, String)>,
    /// Candidate types by file-local scoped name. `"?"` marks unknown; a leading `'='`
    /// stores a deferred expression to resolve later (optionally as `=scope\0expr`).
    pub types: BTreeMap<String, Vec<String>>,
    /// Upper bound of each type parameter (`TypeVar` / generic bound) by scoped name.
    pub type_bounds: BTreeMap<String, String>,
    /// Explicit type aliases, resolved in their declaring scope. An unsupported generic
    /// alias stores `"?"`.
    pub type_aliases: BTreeMap<String, String>,
    /// Runtime type narrowings (e.g. `isinstance` or pattern matches), keyed by `(owner_unit_index, operand)`.
    pub guards: BTreeMap<(usize, String), Vec<String>>,
    /// File-local class names that define a dynamic member fallback (`__getattr__` or index signature).
    pub dynamic: BTreeSet<String>,
    /// File-local class name to the types it only promises to satisfy (`implements` in
    /// TypeScript). They are among its `Unit::bases`, but it inherits no member from them.
    pub promises: BTreeMap<String, Vec<String>>,
    /// Paths a C, C++ or CUDA file includes, as written.
    pub includes: Vec<String>,
    /// Inline `codalu: implements Proto` comments (`#` in Python, `//` in TypeScript),
    /// stored as `(class_local_name, raw_protocol_spelling, start, end)`.
    pub declared_bindings: Vec<(String, String, u32, u32)>,
    /// Byte offset of an explicit type claim by scoped name or expression spelling, surfaced
    /// as diagnostics and review evidence. A claim is a cast, a type assertion, or the
    /// annotation of a variable or attribute that is given an initial value.
    pub claims: BTreeMap<String, u32>,
    /// File-level coverage gaps (such as parse errors) that persist even when no sites match.
    pub gaps: Vec<String>,
    /// Adapter diagnostics as `(start_byte, kind, message)`.
    pub lint: Vec<(u32, LintKind, String)>,
    /// Lookup rules of a language with packages, overloads and extension functions; `None` for
    /// every other language.
    pub scoping: Option<Scoping>,
    /// Raw text retained for resolver configuration files such as `tsconfig.json`.
    pub raw_config: Option<String>,
    /// True when this file is parsed as a raw JSONC TypeScript/JavaScript config (either
    /// directly via `tsconfig*`/`jsconfig*` or promoted via `extends`/`references`), so
    /// reconciliation and caching never confuse ordinary `.json` files with promoted tsconfigs.
    pub ts_config: bool,
}

/// Join two dot-separated path segments without creating leading, trailing, or doubled dots.
///
/// Args:
/// - `scope`: Enclosing module or lexical prefix, possibly empty.
/// - `name`: Local name or dotted suffix, possibly empty.
///
/// Returns:
/// `"{scope}.{name}"`, or the non-empty argument unchanged when either side is empty.
pub fn join(scope: &str, name: &str) -> String {
    if scope.is_empty() {
        name.into()
    } else if name.is_empty() {
        scope.into()
    } else {
        format!("{scope}.{name}")
    }
}

impl Facts {
    /// Compute final own-text hashes for every unit and shrink table capacity.
    ///
    /// To keep change detection focused, a parent unit's digest hashes its `doc`, its own
    /// source slices, and each direct child's name wrapped in NUL delimiters (`\0name\0`)
    /// instead of the child's body. Editing a method body therefore changes only the method's
    /// hash, while adding, removing, or renaming a method also changes the enclosing class.
    ///
    /// Units must be in nesting pre-order with the module at index 0. Overlapping or
    /// out-of-bounds child spans are skipped; unit offsets past `text.len()` panic. An empty
    /// `units` table is accepted and gets no hashes. Also calls `shrink_to_fit()` on `sites`
    /// and `units`, and empties `scope_names`, so no local scope may be added afterwards.
    ///
    /// Args:
    /// - `text`: Original UTF-8 source buffer from which all unit byte spans were taken.
    ///
    /// Returns:
    /// These facts with finalized own-text hashes on every unit.
    pub fn finish(mut self, text: &str) -> Self {
        let mut children = vec![Vec::new(); self.units.len()];
        let mut stack = vec![0];
        for (i, u) in self.units.iter().enumerate().skip(1) {
            while stack.len() > 1 && self.units[*stack.last().unwrap()].end <= u.start {
                stack.pop();
            }
            children[*stack.last().unwrap()].push(i);
            stack.push(i);
        }
        for (i, nested) in children.iter().enumerate() {
            let unit = &self.units[i];
            let mut hash = blake3::Hasher::new();
            hash.update(unit.doc.as_bytes());
            let mut start = unit.start as usize;
            for &j in nested {
                let child = &self.units[j];
                if (child.start as usize) < start || child.end > unit.end {
                    continue;
                }
                hash.update(&text.as_bytes()[start..child.start as usize]);
                hash.update(b"\0")
                    .update(child.name.as_bytes())
                    .update(b"\0");
                start = child.end as usize;
            }
            hash.update(&text.as_bytes()[start..unit.end as usize]);
            self.units[i].hash = hash.finalize().to_hex().to_string();
        }
        // Most files live for the entire session. Drop spare capacity
        // left by the last growth of the two largest per-file arrays.
        self.sites.shrink_to_fit();
        self.units.shrink_to_fit();
        self.scope_names = Default::default();
        self
    }

    /// Initialize per-file tables with line-break offsets and the top-level module unit.
    ///
    /// Args:
    /// - `text`: Decoded UTF-8 source whose byte length fits in `u32`.
    ///
    /// Returns:
    /// Empty [`Facts`] pre-populated with newline offsets and a `"module"` unit at index 0
    /// spanning `0..text.len()`.
    pub fn new(text: &str) -> Self {
        Self {
            newlines: text.match_indices('\n').map(|(i, _)| i as u32).collect(),
            units: vec![Unit {
                kind: "module",
                end: text.len() as u32,
                hash: digest(text.as_bytes()),
                ..Unit::default()
            }],
            ..Self::default()
        }
    }
    /// Append a declaration and assign it a unique file-local name.
    ///
    /// If the immediately preceding unit was marked `overload` with the same name, this
    /// definition absorbs it into `overloads` and widens `start` to cover the whole set
    /// (leaving `hash` to be computed by [`Facts::finish`]). Otherwise, computes the initial
    /// raw-span hash from `source` (panicking if `unit.start..unit.end` is out of bounds)
    /// and disambiguates duplicate names with the first unused `#2`, `#3`, ... suffix.
    /// Call [`Facts::finish`] once all declarations have been added.
    ///
    /// Args:
    /// - `unit`: Declaration in source order with a file-local name.
    /// - `source`: Original decoded source buffer matching `unit`'s byte offsets.
    ///
    /// Returns:
    /// Index of the appended unit, or the existing index when merged onto an overload set.
    pub fn define(&mut self, mut unit: Unit, source: &str) -> usize {
        // In Python and TypeScript, overload stubs appear immediately before their
        // implementation (or consecutive stubs). Stub-only sets keep the final stub as the main unit.
        if let Some(previous) = self.units.last_mut()
            && previous.overload
            && previous.name == unit.name
        {
            let mut earlier = std::mem::take(previous);
            unit.overloads = std::mem::take(&mut earlier.overloads);
            unit.start = earlier.start;
            unit.overloads.push(earlier);
            *previous = unit;
            return self.units.len() - 1;
        }
        unit.hash = digest(&source.as_bytes()[unit.start as usize..unit.end as usize]);
        if self.units.iter().any(|u| u.name == unit.name) {
            let base = unit.name.clone();
            let mut i = 2;
            while self.units.iter().any(|u| u.name == unit.name) {
                unit.name = format!("{base}#{i}");
                i += 1;
            }
        }
        self.units.push(unit);
        self.units.len() - 1
    }
    /// Record an import binding for a file-local scoped name.
    ///
    /// Repeating the same `(key, dest)` is a no-op. If a different destination is recorded
    /// for the same `key` (for example in an `if`/`else` import branch), `imports[key]` is
    /// cleared to `""` to mark it ambiguous and every distinct destination is kept in
    /// `alternatives[key]` so reverse spelling lookup still finds both branches.
    ///
    /// Args:
    /// - `key`: File-local scoped name introduced by the import.
    /// - `dest`: Raw import target before cross-file linking.
    pub fn alias(&mut self, key: String, dest: String) {
        let prior = self
            .imports
            .entry(key.clone())
            .or_insert_with(|| dest.clone());
        if *prior != dest {
            let all = self.alternatives.entry(key).or_default();
            if !prior.is_empty() {
                all.push(std::mem::take(prior));
            }
            if !all.contains(&dest) {
                all.push(dest);
            }
        }
    }
    /// Record a simple value alias (`name = source`), preserving every distinct right-hand
    /// side in insertion order without trying to decide which control-flow branch executes.
    ///
    /// Args:
    /// - `name`: Assigned name in its file-local scope.
    /// - `source`: Written expression of the aliased value or type in that scope.
    pub fn alias_value(&mut self, name: String, source: String) {
        let entries = self.value_aliases.entry(name).or_default();
        if !entries.contains(&source) {
            entries.push(source);
        }
    }

    /// Record a runtime type narrowing (e.g. `isinstance(x, Sub)`) observed inside a unit.
    ///
    /// Narrowings are stored at unit granularity rather than per branch, so a guard can
    /// tighten a `covered` site to `reaches` for the guarded subtype without ruling out
    /// sibling uses elsewhere in the same unit.
    ///
    /// Args:
    /// - `owner`: Index into [`Facts::units`] of the unit containing the guard.
    /// - `operand`: Expression tested by the guard.
    /// - `ty`: Type spelling asserted by the guard.
    pub fn guard(&mut self, owner: usize, operand: &str, ty: &str) {
        self.guards
            .entry((owner, operand.into()))
            .or_default()
            .push(ty.into());
    }

    /// Record one piece of type or initializer evidence for a variable or field,
    /// deduplicating identical entries in insertion order.
    ///
    /// Args:
    /// - `key`: File-local scoped name of the variable or field.
    /// - `value`: Type annotation spelling, deferred initializer prefixed with `'='`, or `"?"` for unknown.
    pub fn bind(&mut self, key: String, value: String) {
        let types = self.types.entry(key).or_default();
        if !types.contains(&value) {
            types.push(value);
        }
    }
    /// Append a candidate use site and index it in `uses` for fast reverse lookup.
    ///
    /// [`SiteKind::SourcePath`] and [`SiteKind::Include`] sites are indexed by their basename
    /// after the last `/`; all other kinds are indexed by [`resolve::last`]. The site starts
    /// with `scope = Scope::Unit(owner)` and `access = Access::Unspecified`; adapters can
    /// refine `scope`, `access`, or `qualifier` on the last entry of `sites`.
    ///
    /// Args:
    /// - `owner`: Index into [`Facts::units`] of the unit responsible for this use.
    /// - `start`: First UTF-8 byte offset of the site in decoded source.
    /// - `end`: Exclusive end UTF-8 byte offset of the site.
    /// - `kind`: Operation represented by this site.
    /// - `expr`: Lookup expression, possibly normalized by the adapter.
    /// - `args`: Kind-specific payload as documented on [`Site::args`].
    pub fn site(
        &mut self,
        owner: usize,
        start: u32,
        end: u32,
        kind: SiteKind,
        expr: &str,
        args: Vec<String>,
    ) {
        self.uses
            .entry(
                if matches!(kind, SiteKind::SourcePath | SiteKind::Include) {
                    expr.rsplit('/').next().unwrap_or(expr).into()
                } else {
                    resolve::last(expr).into()
                },
            )
            .or_default()
            .push(self.sites.len() as u32);
        self.sites.push(Site {
            owner,
            scope: Scope::Unit(owner as u32),
            access: Access::Unspecified,
            start,
            end,
            kind,
            expr: expr.into(),
            args: args.into_iter().map(CompactString::from).collect(),
            qualifier: None,
        });
    }
    /// Allocate a nested scope (such as a lambda) without creating a review unit.
    ///
    /// The scope is named after its `label`: `<local@map>`, and `<local@map~2>` for the second
    /// one with that label in the same scope. The names of the units inside begin with it, and a
    /// reviewer compares two versions of a file unit by unit, by name. So a scope must keep its
    /// name when unrelated code is added before it. A number that counts the scopes of the file
    /// does not: one more callback at the top of a test file would rename every function that is
    /// local to a later one. With a label only a sibling with the same label can do that.
    ///
    /// Args:
    /// - `parent`: Enclosing file-local lexical scope name.
    /// - `label`: What the scope is, as specific as the code itself says it: the function a
    ///   callback is passed to and the title given with it, or else the kind of syntax. Characters
    ///   other than ASCII letters, digits, `_` and `-` are left out, because names are split
    ///   at dots, brackets and `#`.
    /// - `kind`: Whether the scope is a function's.
    ///
    /// Returns:
    /// [`Scope::Local`] handle valid for this `Facts` instance.
    pub fn local_scope(&mut self, parent: &str, label: &str, kind: LocalKind) -> Scope {
        let index = self.local_scopes.len();
        let label: String = label
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'))
            .collect();
        let count = self
            .scope_names
            .entry(join(parent, &format!("<local@{label}>")))
            .or_default();
        *count += 1;
        let number = if *count > 1 {
            format!("~{count}")
        } else {
            String::new()
        };
        self.local_scopes.push(LocalScope {
            name: join(parent, &format!("<local@{label}{number}>")),
            kind,
        });
        Scope::Local(index as u32)
    }

    /// Resolve a [`Scope`] handle to its file-local lexical prefix string.
    ///
    /// Args:
    /// - `scope`: Scope allocated in this file. Panics if the index is out of range.
    ///
    /// Returns:
    /// The unit's file-local name or the local scope's synthetic name.
    pub fn scope_name(&self, scope: Scope) -> &str {
        match scope {
            Scope::Unit(i) => &self.units[i as usize].name,
            Scope::Local(i) => &self.local_scopes[i as usize].name,
        }
    }

    /// Build conservative fallback facts when a source file cannot be parsed.
    ///
    /// Harvesting every identifier-like token as a [`SiteKind::Text`] site ensures that a
    /// syntax error introduced mid-edit surfaces as `unknown` candidates plus a coverage gap,
    /// instead of silently losing references or reusing stale exclusions from an earlier parse.
    ///
    /// Args:
    /// - `text`: Current file text (possibly lossily decoded) with byte length fitting in `u32`.
    /// - `reason`: Human-readable parse failure reason recorded in `gaps`.
    ///
    /// Returns:
    /// Module-only [`Facts`] carrying `reason` in `gaps` and a [`SiteKind::Text`] site for
    /// every contiguous alphanumeric/underscore token.
    pub fn broken(text: &str, reason: String) -> Self {
        let mut f = Self::new(text);
        f.gaps.push(reason);
        for word in text
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|s| !s.is_empty())
        {
            let pos = (word.as_ptr() as usize - text.as_ptr() as usize) as u32;
            f.site(
                0,
                pos,
                pos + word.len() as u32,
                SiteKind::Text,
                word,
                vec![],
            );
        }
        f
    }
}
