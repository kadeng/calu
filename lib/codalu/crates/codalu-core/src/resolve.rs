//! Checkout-wide name resolution, contract obligation tracking, and impact analysis.
//!
//! A [`View`] combines the linked [`File`] entries for one snapshot of a checkout so
//! callers can ask what an edit affects ([`View::changes`], [`View::impact`]), which
//! contract obligations exist ([`View::bindings`]), what a unit calls ([`View::callees`]),
//! and where annotations are missing ([`View::lint`], [`View::duck_types`]).
//!
//! # How obligations and `covered` work
//!
//! Suppose `draw(s: Shape)` calls `s.paint()` and a caller passes a `Circle`.
//! [`View::impact`] marks `s.paint()` as `covered` for `Circle.paint` only when the
//! view also records an obligation for `Circle.paint` to honor `Shape.paint` (viewable
//! via [`View::bindings`]). Codalu only establishes that the obligation exists; the
//! reviewer still decides whether `Circle.paint` actually satisfies `Shape.paint`'s contract.
//!
//! # Snapshot invariants
//!
//! All definition IDs are module-qualified (`pkg.mod.Class.method`). File tables, lexical
//! scopes, and witness indices belong to one consistent [`View`]; derive a new snapshot
//! with [`View::refresh`] or [`View::build`] rather than mutating tables in place.

mod by_name;
mod calls;
mod duck_types;
mod exports;
mod impact;
mod indirect;
mod overloads;
mod protocols;
mod python_exports;
mod rust_traits;
mod scoping;
mod transfers;
mod types;
use crate::{Access, Facts, Language, LintKind, Site, SiteKind, Unit, join};
pub use duck_types::DuckTypeOptions;
pub use impact::{Meaning, Origin};
pub use protocols::ProtocolConfig;
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::{BTreeMap as Map, BTreeSet as Set},
    sync::Arc,
};

/// One file linked into a specific checkout snapshot.
///
/// Unchanged source bytes can share the same `Arc<Facts>` across views even when
/// a file move, re-export edit, or dependency update changes `module`, `links`,
/// `module_exports`, `default_export`, `parent_modules`, or `scoped_links`.
#[derive(Clone)]
pub struct File {
    /// Syntax and file-local symbol tables extracted from the decoded file.
    pub facts: Arc<Facts>,
    /// Content hash of the original file bytes reported alongside query locations.
    pub hash: String,
    /// Source language of this file, derived once at parse time instead of re-probing suffixes.
    pub language: Language,
    /// Checkout-relative source root prefix owning this file (empty when at checkout root).
    pub source_root: String,
    /// Importable module path, including a `project::` prefix when multi-project scoping is configured.
    pub module: String,
    /// View-specific map from raw import spellings (or Rust crate names) to resolved module
    /// paths, consulted before falling back to relative module lookup.
    pub links: Map<String, String>,
    /// External module export table (`exported_name -> qualified_destination`, or `""` when
    /// ambiguous) populated by module linkers (e.g. TS/JS `export *` and named re-exports).
    /// Kept separate from local lexical `aliases` so re-exports never shadow private locals.
    pub module_exports: Map<String, String>,
    /// Resolved target of a CommonJS or TypeScript `export =` single-value module export
    /// (`module.exports = value`), consulted when external callers import or call the module.
    pub default_export: Option<String>,
    /// Logical ancestor module chain for Rust `#[path]`-mounted files, ordered nearest-parent
    /// first (`parent_modules[0]` is `super::`, `parent_modules[1]` is `super::super::`, ...).
    /// A `"?"` entry marks an ambiguous mount so [`relative_in`] refuses to guess across it.
    pub parent_modules: Vec<String>,
    /// Packages and classes whose names the file uses without naming them, for a file with
    /// [`crate::Facts::scoping`]: the first entry that has a name decides. The entries of one
    /// inner list are equal.
    pub namespaces: Vec<Vec<String>>,
    /// Inline-module-scoped links `(inline_mod_scope, raw_import) -> resolved_module`,
    /// keeping Rust inline `mod a` / `mod b` imports isolated from file-root scope.
    pub scoped_links: Map<(String, String), String>,
    /// True when sites in this file are in scope for `impact`, `lint`, and `duck_types`
    /// (false for dependency stubs and out-of-scope roots).
    pub review: bool,
    /// True when the owning source root was configured as a test root (used by callers
    /// when reporting file metadata and linking Rust test modules).
    pub is_test: bool,
}
/// All files in one checkout view, keyed by normalized checkout-relative path in sorted
/// order so queries and witness indices remain deterministic across runs.
/// Unchanged files can share the whole `Arc<File>` with an earlier view.
pub type Files = Map<String, Arc<File>>;

/// Evidence establishing why an implementation owes a declaration its contract.
///
/// Transfer witnesses store `(file, site)` indices into the current view rather than
/// copied paths and spans, so locations are recovered fresh from the queried view and
/// never go stale across body edits.
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd)]
enum Witness {
    /// Class whose MRO selects this implementation for the base/trait declaration, or the ID
    /// of the implemented trait for a Rust trait implementation on a type outside the checkout.
    Inheritance(String),
    /// Language-wide convention (such as iteration or equality) detected by the adapter.
    Convention,
    /// Explicit implementation of an external trait whose callers also need review.
    External,
    /// Caller-supplied oracle verdict from [`ProtocolConfig::declared`].
    Declared,
    /// Inline `codalu: implements Proto` comment attached to a class.
    Comment {
        /// Checkout-relative path of the file containing the comment.
        path: String,
        /// First UTF-8 byte offset of the comment.
        start: u32,
        /// Exclusive end UTF-8 byte offset of the comment.
        end: u32,
    },
    /// Direct typed hand-over site where a concrete value met a protocol slot.
    Transfer {
        /// Index into `View::paths`.
        file: usize,
        /// Index into that file's `Facts::sites`.
        site: usize,
    },
    /// Unjudged structural match awaiting a one-shot LLM oracle decision.
    Structural(String),
}
/// Classify the review question supported by an obligation's witnesses.
///
/// A direct typed hand-over alone only requires compatibility at the hand-over site,
/// whereas an explicit contract (inheritance, language convention, external trait,
/// inline comment, or caller-declared binding) binds the implementation generally.
/// Unjudged structural matches stay `"potential"` until confirmed or excluded.
///
/// Args:
/// - `witnesses`: Non-empty evidence list for one `(implementation, declaration)` pair.
///
/// Returns:
/// `"potential"` if every witness is `Structural`, `"compatibility"` if every witness
/// is `Transfer`, or `"conformance"` when any explicit contract witness is present.
fn check_kind(witnesses: &[Witness]) -> &'static str {
    if witnesses
        .iter()
        .all(|w| matches!(w, Witness::Structural(_)))
    {
        "potential"
    } else if witnesses
        .iter()
        .all(|w| matches!(w, Witness::Transfer { .. }))
    {
        "compatibility"
    } else {
        "conformance"
    }
}

/// Precomputed obligation table keyed by `(implementation_id, declaration_id)`.
type Obligations = Map<(String, String), Vec<Witness>>;

/// Resolved symbol tables, hierarchies, and contract obligations for one checkout snapshot.
///
/// Build a `View` with [`View::build`] (or derive an incremental update via [`View::refresh`]),
/// configure query options (`idioms`, `checkout`, `qualified_config_names`), and share it
/// read-only across queries. Do not mutate `files`, `defs`, or `bases` in place — internal
/// tables reference them by path and unit index, so desynchronizing them can panic.
#[derive(Clone)]
pub struct View {
    /// Call idioms known to invoke a member indirectly. Each `(function, member, arg_index)`
    /// names the callee, the invoked member, and the zero-based argument supplying the
    /// receiver (`None` uses the call's own receiver).
    pub idioms: Vec<(String, String, Option<usize>)>,
    /// Checkout root used to normalize absolute source paths found in configuration files.
    /// The resolver compares paths lexically and never accesses the filesystem.
    pub checkout: std::path::PathBuf,
    /// When true, ignore unqualified short names in configuration lookup/text sites.
    pub qualified_config_names: bool,
    /// Elapsed microseconds at [`View::build`] checkpoints (`"tables"`, `"roles"`, `"transfers"`,
    /// `"obligations"`). Some intervals nest; empty after an incremental [`View::refresh`].
    pub timings: Map<&'static str, u128>,
    /// All indexed files in sorted path order, including declaration-only `@deps/` files.
    pub files: Files,
    /// Coverage gaps (discovery, linking, syntax, duplicates, alias cycles, budget limits)
    /// that callers must weigh alongside query results.
    pub gaps: Vec<Value>,
    /// Discovery and linking gaps passed to [`View::build`], kept to detect changes on refresh.
    incoming_gaps: Arc<Vec<Value>>,
    /// Gaps accumulated before per-file transfer scans (discovery, linking, syntax, duplicates, cycles).
    base_gaps: Arc<Vec<Value>>,
    /// Gaps emitted by protocol analysis (such as ambiguous `ProtocolConfig` entries), preserved
    /// across incremental [`View::refresh`] gap rebuilds.
    analysis_gaps: Arc<Vec<Value>>,
    /// Inclusive-exclusive slice inside `base_gaps` occupied by `package_export_gaps`, refreshed
    /// incrementally whenever edited files change export consumers.
    export_gaps_span: (usize, usize),
    /// Inheritance, convention, and external-trait obligations before transfers and protocol analysis.
    base_obligations: Arc<Obligations>,
    /// Qualified unit ID to `(path, unit_index)`. Duplicate IDs emit a gap and keep the last path.
    pub defs: Arc<Map<String, (String, usize)>>,
    /// Qualified local alias ID to raw target ID (empty string marks an ambiguous binding).
    aliases: Arc<Map<String, String>>,
    /// Qualified external module export ID (`module.name`) to target ID (`""` when ambiguous),
    /// consulted only across module boundaries so re-exports never shadow local private helpers.
    module_exports: Arc<Map<String, String>>,
    /// Module ID to its resolved CJS / `export =` single-value export target.
    module_defaults: Arc<Map<String, String>>,
    /// Post-link refined unit kinds (e.g. Python `@cached_property`, `@Base.prop.setter`)
    /// kept outside immutable `Arc<Facts>` so snapshots can share syntax tables safely.
    resolved_kinds: Arc<Map<String, &'static str>>,
    /// Post-link Rust standard trait convention contracts (`std.<mod>.<Trait>.<method>`).
    resolved_conventions: Arc<Map<String, String>>,
    /// Post-link Rust external trait contracts (`std.default.Default.default`, `serde.Serialize.serialize`).
    resolved_externals: Arc<Map<String, String>>,
    /// Rust glob-import targets (`scope.*` -> expanded module prefixes) for `resolve_name`.
    globs: Map<String, Vec<String>>,
    /// Bare method names supplied by Rust blanket `impl`s that are unbounded or have only
    /// external unindexed bounds.
    external_blanket_methods: Set<String>,
    /// Out-of-line Rust implementation method ID to its resolved receiver type ID.
    impl_owners: Arc<Map<String, String>>,
    /// Qualified Rust trait-impl method ID to the resolved trait ID it implements.
    impl_contracts: Arc<Map<String, String>>,
    /// `(type_id, trait_id, method_name)` to implementing method ID for Rust UFCS dispatch.
    trait_impl_methods: Arc<Map<(String, String, String), String>>,
    /// Indexed dataclass hooks, callback tables, and indirect/conditional binding change table.
    indirect: Arc<indirect::Indirect>,
    /// Direct base classes, interfaces, or traits in lookup order (with redundant Rust supertraits reduced).
    pub bases: Arc<Map<String, Vec<String>>>,
    /// Precomputed C3 method resolution orders for classes without hierarchy cycles or conflicts.
    linearizations: Arc<Map<String, Vec<String>>>,
    /// Qualified name of a top-level declaration, without its file, to its units, for files
    /// with [`crate::Facts::scoping`].
    packages: Arc<Map<String, Vec<String>>>,
    /// Bare name to the functions with parameters in those files.
    callables: Arc<Map<String, Vec<String>>>,
    /// Bare names of all fields and properties in those files.
    values: Arc<Set<String>>,
    /// Bare names of everything declared in a class in those files.
    members: Arc<Set<String>>,
    /// Package and name of each extension method that is declared in a static class.
    extension_methods: Arc<Map<String, Vec<String>>>,
    /// Classes among the names in [`File::namespaces`], as written there.
    opened_classes: Arc<Set<String>>,
    /// Bare names of everything in [`View::packages`].
    public_names: Arc<Set<String>>,
    /// Class with several parts to all its parts.
    parts: Arc<Map<String, Vec<String>>>,
    /// Bare name to its units in C, C++ and CUDA files.
    named: Arc<Map<String, Vec<String>>>,
    /// Names, without directories, of the files those files include.
    included: Arc<Set<String>>,
    /// Final `(implementation, declaration)` contract obligations and their witnesses.
    obligations: Arc<Obligations>,
    /// Type/protocol ID to all concrete classes (and subtypes) that can provide it at runtime.
    providers: Arc<Map<String, Set<String>>>,
    /// Qualified IDs of named structural protocols (Python `Protocol` subclasses and TS interfaces).
    protocols: Set<String>,
    /// Caller-supplied oracle verdicts (declared and excluded `(provider, protocol)` pairs).
    protocol_config: ProtocolConfig,
    /// Named protocols with at least one own or inherited member, mapped to their member slots.
    /// Optional members are included and marked with `RoleDecl::optional`. Constructors and
    /// methods governed by a language-wide convention are left out.
    protocol_roles: Arc<protocols::Roles>,
    /// All `(class, protocol)` pairs that structurally satisfy required member names and call shapes.
    structural_matches: Arc<Set<(String, String)>>,
    /// `(class, protocol)` pairs bound by inheritance, inline comments, oracle verdicts, or direct transfers.
    bound_pairs: Arc<Set<(String, String)>>,
    /// `(class, protocol)` pairs excluded by [`ProtocolConfig::excluded`] without an explicit binding.
    excluded_pairs: Arc<Set<(String, String)>>,
    /// Structural matches neither explicitly bound nor excluded, awaiting a one-shot oracle verdict.
    pending_protocol_matches: Arc<Set<(String, String)>>,
    /// Additional qualified decorators trusted to preserve a function's declared return annotation.
    pub preserving_decorators: Set<String>,
    /// Reverse spelling index: resolved target ID to every alias basename used to import/re-export it.
    spellings: Arc<Map<String, Set<String>>>,
    /// Cached callee spellings for protocol-accepting parameter slots, reused by incremental refresh.
    transfer_names: Set<String>,
    /// Cached protocol, alias, and type-parameter spellings used to prefilter transfer annotations.
    role_names: Set<String>,
    /// Cached protocol-accepting parameter slots per function/constructor, reused by incremental refresh.
    transfer_slots: Arc<transfers::Slots>,
    /// Per-file transfer scan results aligned by index with `paths`.
    file_transfers: Arc<Vec<transfers::FileTransfers>>,
    /// Sorted file paths matching `files.keys()`, used for compact `Witness::Transfer` indices.
    paths: Arc<Vec<String>>,
}
/// Check whether a resolved declaration ID matches `target`, allowing `id` to match
/// a numbered conditional variant such as `Class.method#2`.
///
/// Args:
/// - `id`: Resolved member or definition ID (typically unnumbered).
/// - `target`: Target ID being queried, possibly carrying a `#N` disambiguation suffix.
///
/// Returns:
/// True when `id == target` or `target` starts with `"{id}#"`.
fn matches_target(id: &str, target: &str) -> bool {
    id == target
        || target
            .strip_prefix(id)
            .and_then(|suffix| suffix.strip_prefix('#'))
            .is_some_and(|digits| !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()))
}

/// Extract the bare identifier spelling used to look up a declaration.
///
/// Strips any `#N` numeric duplicate disambiguation suffix (e.g. `draw#2` or `#secret#2`)
/// when preceded by a non-empty name, preserving JS/TS private member names such as `#secret`.
///
/// Args:
/// - `name`: Dot-qualified ID or bare name, possibly carrying a `#N` suffix.
///
/// Returns:
/// Final dot-separated component without any trailing `#N` duplicate suffix.
pub fn last(name: &str) -> &str {
    let segment = name.rsplit('.').next().unwrap_or(name);
    if let Some((base, suffix)) = segment.rsplit_once('#')
        && !base.is_empty()
        && !suffix.is_empty()
        && suffix.bytes().all(|b| b.is_ascii_digit())
    {
        return base;
    }
    segment
}
/// Strip any multi-project `project::` prefix to recover the module-relative import spelling.
///
/// Use only for matching standard-library/third-party conventions (such as `torch.nn.Module`)
/// and for user-facing name completion. Distinct projects with identical module names still
/// keep distinct qualified unit IDs.
///
/// Args:
/// - `id`: Resolved name, possibly prefixed by `<project>::`.
///
/// Returns:
/// Substring after the first `::`, or `id` unchanged if no project prefix is present.
fn unscoped(id: &str) -> &str {
    id.split_once("::").map_or(id, |(_, name)| name)
}

/// Find the namespace that contains a declaration.
///
/// Args:
/// - `n`: File-local or qualified name.
///
/// Returns:
/// All components except the last, or the empty string for a bare name.
pub fn parent(n: &str) -> &str {
    n.rsplit_once('.').map_or("", |p| p.0)
}
/// Resolve an import's starting destination relative to `file`, before alias expansion.
///
/// Convenience wrapper around [`relative_in`] using module-root scope `""`.
///
/// Args:
/// - `file`: Importing file with its assigned module name and view-specific links.
/// - `path`: Checkout-relative path, used to detect package initializers.
/// - `raw`: Written import spelling or adapter link key.
///
/// Returns:
/// Qualified destination spelling before alias expansion. Excess leading dots stop at the root.
pub fn relative(file: &File, path: &str, raw: &str) -> String {
    relative_in(file, path, "", raw)
}

/// Resolve an import's starting destination relative to `file` inside lexical `scope`.
///
/// Lookup order:
/// 1. Exact hit in `file.scoped_links` walking outward from `scope` (for Rust inline `mod`
///    imports isolated from file-root scope), then exact hit in `file.links`.
/// 2. For non-relative paths in Rust files (no leading `.`), check `scoped_links` / `links`
///    for the first segment (workspace/extern crates), otherwise prefix non-stdlib paths
///    (`std`/`core`/`alloc`/`crate`) with the crate root.
/// 3. For leading-dot relative paths, step up enclosing packages from `file.module`. Package
///    initializers (`__init__.py`, `__init__.pyi`) and Rust files already represent their own
///    module/package directory, so one leading dot stays in `file.module` (0 parent steps).
///    When `file.parent_modules` is non-empty (for Rust `#[path]`-mounted files), each parent
///    step (`..`) consumes one entry from `parent_modules` before stepping up by `parent(...)`;
///    a `"?"` entry terminates resolution as `"?"` (ambiguous mount).
///
/// Args:
/// - `file`: Importing file with its assigned module name, `parent_modules`, and view links.
/// - `path`: Checkout-relative path, used to detect package initializers.
/// - `scope`: File-local lexical scope where the import appears (`""` at module root).
/// - `raw`: Written import spelling or adapter link key.
///
/// Returns:
/// Qualified destination spelling before alias expansion. Excess leading dots stop at the root.
pub fn relative_in(file: &File, path: &str, scope: &str, raw: &str) -> String {
    if !scope.is_empty() && !file.scoped_links.is_empty() {
        let mut cur = scope;
        loop {
            if let Some(dest) = file.scoped_links.get(&(cur.to_owned(), raw.to_owned())) {
                return dest.clone();
            }
            if cur.is_empty() {
                break;
            }
            cur = parent(cur);
        }
    }
    if let Some(dest) = file.links.get(raw) {
        return dest.clone();
    }
    let count = raw.len() - raw.trim_start_matches('.').len();
    if count == 0 {
        if file.language.is_rust() && !raw.is_empty() {
            let (head, tail) = raw.split_once('.').unwrap_or((raw, ""));
            if !scope.is_empty() && !file.scoped_links.is_empty() {
                let mut cur = scope;
                loop {
                    if let Some(root) = file.scoped_links.get(&(cur.to_owned(), head.to_owned())) {
                        return join(root, tail);
                    }
                    if cur.is_empty() {
                        break;
                    }
                    cur = parent(cur);
                }
            }
            if let Some(root) = file.links.get(head) {
                return join(root, tail);
            }
            if !matches!(head, "std" | "core" | "alloc" | "crate") {
                return join(file.links.get("crate").map_or("crate", String::as_str), raw);
            }
        }
        return raw.into();
    }
    let is_dir_mod =
        path.ends_with("__init__.py") || path.ends_with("__init__.pyi") || file.language.is_rust();
    let steps = count.saturating_sub(usize::from(is_dir_mod));
    let mut root = file.module.as_str();
    let mut remaining = steps;
    for ancestor in &file.parent_modules {
        if remaining == 0 {
            break;
        }
        if ancestor.is_empty() || ancestor == "?" {
            return "?".into();
        }
        root = ancestor.as_str();
        remaining -= 1;
    }
    for _ in 0..remaining {
        root = parent(root);
    }
    join(root, raw.trim_start_matches('.'))
}
/// Resolve a literal path against an indexed directory without accessing
/// the filesystem. A path may refer to an overlay that exists only in memory.
///
/// Args:
/// - `root`: Canonical checkout path, or empty for an in-memory view.
/// - `directory`: Checkout-relative directory containing the reference.
/// - `literal`: Absolute or relative path from the referencing file.
///
/// Returns:
/// A slash-separated checkout key, or `None` for paths outside the root or
/// unrepresentable in UTF-8. No symlinks are followed.
pub fn indexed_path(
    root: &std::path::Path,
    directory: &std::path::Path,
    literal: &str,
) -> Option<String> {
    use std::path::Component;
    let mut path = std::path::PathBuf::new();
    for part in root.join(directory).join(literal).components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                if !path.pop() {
                    return None;
                }
            }
            _ => path.push(part),
        }
    }
    let key = path.strip_prefix(root).ok()?.to_str()?;
    Some(if cfg!(windows) {
        key.replace('\\', "/")
    } else {
        key.to_owned()
    })
}

/// Extract the part of a type spelling used to look up a base class.
///
/// Args:
/// - `t`: Possibly quoted or parameterized type.
///
/// Returns:
/// Trimmed unquoted prefix before `[` or `<`. The `<local@...>` in the name of a class that is
/// declared in a function or block belongs to the name.
pub fn bare(t: &str) -> &str {
    let name = t.trim().trim_matches(['\'', '"']);
    let mut brackets = name.match_indices(['[', '<']);
    let end = brackets.find(|(at, _)| !name[*at..].starts_with("<local@"));
    end.map_or(name, |(at, _)| &name[..at])
}
/// Recognize Python's built-in exception classes by their resolved name.
///
/// An instance of one of them is no `None`, no built-in value such as a `str`, and no
/// instance of a project class. So a project class that inherits from one, and from
/// nothing else outside the project, has instances whose types are all known.
///
/// Args:
/// - `name`: Resolved class name. A built-in resolves to its bare name or to
///   `builtins.<name>`; a project class of the same short name resolves to its module
///   path and is not one.
///
/// Returns:
/// True for `BaseException`, `Exception` and the classes below them in Python's built-in
/// exception hierarchy, warnings and exception groups included. False for every other
/// name, an exception of a library module such as `json.JSONDecodeError` included.
fn python_exception(name: &str) -> bool {
    matches!(
        name.strip_prefix("builtins.").unwrap_or(name),
        "BaseException"
            | "BaseExceptionGroup"
            | "GeneratorExit"
            | "KeyboardInterrupt"
            | "SystemExit"
            | "Exception"
            | "ArithmeticError"
            | "FloatingPointError"
            | "OverflowError"
            | "ZeroDivisionError"
            | "AssertionError"
            | "AttributeError"
            | "BufferError"
            | "EOFError"
            | "ExceptionGroup"
            | "ImportError"
            | "ModuleNotFoundError"
            | "LookupError"
            | "IndexError"
            | "KeyError"
            | "MemoryError"
            | "NameError"
            | "UnboundLocalError"
            | "OSError"
            | "EnvironmentError"
            | "IOError"
            | "BlockingIOError"
            | "ChildProcessError"
            | "ConnectionError"
            | "BrokenPipeError"
            | "ConnectionAbortedError"
            | "ConnectionRefusedError"
            | "ConnectionResetError"
            | "FileExistsError"
            | "FileNotFoundError"
            | "InterruptedError"
            | "IsADirectoryError"
            | "NotADirectoryError"
            | "PermissionError"
            | "ProcessLookupError"
            | "TimeoutError"
            | "ReferenceError"
            | "RuntimeError"
            | "NotImplementedError"
            | "PythonFinalizationError"
            | "RecursionError"
            | "StopAsyncIteration"
            | "StopIteration"
            | "SyntaxError"
            | "IndentationError"
            | "TabError"
            | "SystemError"
            | "TypeError"
            | "ValueError"
            | "UnicodeError"
            | "UnicodeDecodeError"
            | "UnicodeEncodeError"
            | "UnicodeTranslateError"
            | "Warning"
            | "BytesWarning"
            | "DeprecationWarning"
            | "EncodingWarning"
            | "FutureWarning"
            | "ImportWarning"
            | "PendingDeprecationWarning"
            | "ResourceWarning"
            | "RuntimeWarning"
            | "SyntaxWarning"
            | "UnicodeWarning"
            | "UserWarning"
    )
}

/// Recognize nominal Python built-in values, including standard spelling
/// variants for the collection types. Abstract mappings and protocols
/// are deliberately outside this set.
///
/// Args:
/// - `ty`: Resolved type spelling, possibly with arguments.
///
/// Returns:
/// True when the outer type names a supported built-in.
fn python_builtin(ty: &str) -> bool {
    matches!(
        bare(ty),
        "str"
            | "bytes"
            | "int"
            | "float"
            | "bool"
            | "dict"
            | "list"
            | "tuple"
            | "set"
            | "frozenset"
            | "typing.Dict"
            | "typing.List"
            | "typing.Tuple"
            | "typing.Set"
            | "typing.FrozenSet"
            | "builtins.str"
            | "builtins.bytes"
            | "builtins.int"
            | "builtins.float"
            | "builtins.bool"
            | "builtins.dict"
            | "builtins.list"
            | "builtins.tuple"
            | "builtins.set"
            | "builtins.frozenset"
    )
}

/// Serialize the review units of one file from its own text alone, with the lines they span.
///
/// Args:
/// - `facts`: Facts of the file.
///
/// Returns:
/// One JSON object per unit in source order, the module first: the fields of [`Unit`],
/// `line` and `end_line` (1-based, inclusive), and `binds`, the sorted names the unit's own
/// code binds: imports, assigned names, parameters, attributes and type aliases. Not among
/// them are the units inside it, macros, and names from a wildcard import. `imports` lists
/// those of `binds` that an import alone binds; [`View::changes`] reports each one that
/// means something else in a later view.
pub fn unit_rows(facts: &Facts) -> Vec<Value> {
    let line_of = |offset: u32| facts.newlines.partition_point(|n| *n < offset) + 1;
    let mut binds: Map<&str, Set<&str>> = Map::new();
    let bound = facts
        .types
        .keys()
        .chain(facts.imports.keys())
        .chain(facts.specifiers.keys())
        .chain(facts.value_aliases.keys())
        .chain(facts.type_aliases.keys())
        .chain(facts.callback_tables.keys());
    // The tables also hold keys that no code binds: `*` for a wildcard import, the resolver's
    // own keys for the parts of a pattern, and JavaScript's `this`.
    let is_name = |s: &str| {
        !matches!(s, "" | "this")
            && s.chars()
                .all(|c| c.is_alphanumeric() || matches!(c, '_' | '$'))
    };
    for name in bound {
        if is_name(last(name)) {
            binds.entry(parent(name)).or_default().insert(last(name));
        }
    }
    let mut imports: Map<&str, Set<&str>> = Map::new();
    for (name, destination) in &facts.imports {
        // Several imports, an assignment or a definition can bind the same name: an empty
        // destination, an entry in one of the tables of values, or a unit. Then the import
        // alone does not say what the name means.
        let bound_twice = destination.is_empty()
            || facts.types.contains_key(name)
            || facts.value_aliases.contains_key(name)
            || facts.units.iter().any(|u| u.name == *name);
        if is_name(last(name)) && !bound_twice {
            imports.entry(parent(name)).or_default().insert(last(name));
        }
    }
    facts
        .units
        .iter()
        .map(|u| {
            let mut row = json!(u);
            row["binds"] = json!(binds.get(u.name.as_str()).cloned().unwrap_or_default());
            row["imports"] = json!(imports.get(u.name.as_str()).cloned().unwrap_or_default());
            row["line"] = json!(line_of(u.start));
            row["end_line"] = json!(line_of(u.end.saturating_sub(1)));
            row
        })
        .collect()
}

/// Check whether two files agree on all externally visible type bindings
/// (module globals and class attributes). Function-local variables are ignored unless the
/// same scoped name is an import, a value alias or a type alias in one of the two files.
///
/// Args:
/// - `a`: Previous file facts with the same unit declarations as `b`.
/// - `b`: Updated file facts.
///
/// Returns:
/// True when all entries in `types` that are not ignored are identical.
fn visible_types_equal(a: &Facts, b: &Facts) -> bool {
    let containers: Set<&str> = a
        .units
        .iter()
        .filter(|u| matches!(u.kind, "class" | "module"))
        .map(|u| u.name.as_str())
        .collect();
    let is_visible = |key: &str| {
        !key.contains('.')
            || containers.contains(parent(key))
            || a.imports.contains_key(key)
            || b.imports.contains_key(key)
            || a.value_aliases.contains_key(key)
            || b.value_aliases.contains_key(key)
            || a.type_aliases.contains_key(key)
            || b.type_aliases.contains_key(key)
    };
    let mut left = a.types.iter().filter(|(k, _)| is_visible(k));
    let mut right = b.types.iter().filter(|(k, _)| is_visible(k));
    loop {
        match (left.next(), right.next()) {
            (Some(x), Some(y)) if x == y => {}
            (None, None) => return true,
            _ => return false,
        }
    }
}

/// Check whether two units have identical interface-level signatures for
/// incremental refresh (ignoring body hashes, docstrings and byte offsets).
///
/// Args:
/// - `x`: Previous unit declaration.
/// - `y`: Updated unit declaration.
///
/// Returns:
/// True when all signature, decorator, base, modifier and overload details match.
fn unit_interface_equal(x: &Unit, y: &Unit) -> bool {
    x.name == y.name
        && x.kind == y.kind
        && x.signature == y.signature
        && x.params == y.params
        && x.bound_arity == y.bound_arity
        && x.call_shape == y.call_shape
        && x.decorators == y.decorators
        && x.convention == y.convention
        && x.returns == y.returns
        && x.bases == y.bases
        && x.overload == y.overload
        && x.optional == y.optional
        && x.is_static == y.is_static
        && x.is_trait == y.is_trait
        && x.metaclass == y.metaclass
        && x.declared == y.declared
        && x.overloads.len() == y.overloads.len()
        && x.overloads
            .iter()
            .zip(&y.overloads)
            .all(|(ox, oy)| unit_interface_equal(ox, oy))
}

impl View {
    /// Derive an updated view after an edit without mutating `self`.
    ///
    /// When the file set, module links, declarations, imports, visible types, and incoming `gaps`
    /// are unchanged (for example, edits confined to function bodies or updated `protocol_config`),
    /// reuses all shared symbol/hierarchy tables and only rescans direct transfers for the edited
    /// files. Otherwise falls back to a full [`View::build`]. An I/O gap in either snapshot, or an
    /// edited file with a gap of its own (such as a syntax error) before or after the edit, always
    /// causes the full rebuild.
    ///
    /// Preserved options:
    /// - Both paths preserve `preserving_decorators`, `checkout`, and `qualified_config_names`.
    /// - Incremental reuse also preserves `idioms` and leaves `timings` empty.
    /// - A full rebuild leaves `idioms` empty (callers must re-apply `idioms` after `refresh`).
    ///
    /// Args:
    /// - `files`: Complete linked file set after the edit, with accurate content hashes.
    /// - `gaps`: Discovery and linking gaps for the new snapshot.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for the new snapshot.
    ///
    /// Returns:
    /// A new view with tables matching a cold [`View::build`] for the same inputs.
    pub fn refresh(&self, files: Files, gaps: Vec<Value>, protocol_config: ProtocolConfig) -> Self {
        let mut changed_indices = vec![];
        // Any I/O gap indicates an incomplete read, so force a full rebuild rather than
        // carrying potentially partial tables across an I/O error or recovery.
        let reusable = gaps == *self.incoming_gaps
            && !gaps.iter().any(|g| g.get("io").is_some())
            && !self.gaps.iter().any(|g| g.get("io").is_some())
            && files.len() == self.files.len()
            && files.iter().zip(&self.files).enumerate().all(
                |(idx, ((path, file), (old_path, previous)))| {
                    if path != old_path {
                        return false;
                    }
                    if Arc::ptr_eq(file, previous) {
                        return true;
                    }
                    if file.module != previous.module
                        || file.language != previous.language
                        || file.source_root != previous.source_root
                        || file.review != previous.review
                        || file.links != previous.links
                        || file.module_exports != previous.module_exports
                        || file.default_export != previous.default_export
                        || file.parent_modules != previous.parent_modules
                        || file.scoped_links != previous.scoped_links
                        || file.namespaces != previous.namespaces
                    {
                        return false;
                    }
                    if file.hash == previous.hash {
                        return true;
                    }
                    let (a, b) = (&previous.facts, &file.facts);
                    if !a.gaps.is_empty()
                        || !b.gaps.is_empty()
                        || a.imports != b.imports
                        || a.alternatives != b.alternatives
                        || a.exports != b.exports
                        || a.reexports != b.reexports
                        || a.cjs_export != b.cjs_export
                        || a.submodules != b.submodules
                        || a.python_exports != b.python_exports
                        || a.external_contracts != b.external_contracts
                        || a.impl_blocks != b.impl_blocks
                        || a.impl_traits != b.impl_traits
                        || a.export_all != b.export_all
                        || a.specifiers != b.specifiers
                        || a.value_aliases != b.value_aliases
                        || a.decorator_keywords != b.decorator_keywords
                        || a.constructor_fields != b.constructor_fields
                        || a.callback_tables != b.callback_tables
                        || !visible_types_equal(a, b)
                        || a.type_bounds != b.type_bounds
                        || a.type_aliases != b.type_aliases
                        || a.dynamic != b.dynamic
                        || a.declared_bindings != b.declared_bindings
                        || a.includes != b.includes
                        || match (&a.scoping, &b.scoping) {
                            (Some(a), Some(b)) => !a.same_interface(b),
                            (None, None) => false,
                            _ => true,
                        }
                        || a.units.len() != b.units.len()
                        || a.units
                            .iter()
                            .zip(&b.units)
                            .any(|(x, y)| !unit_interface_equal(x, y))
                    {
                        return false;
                    }
                    changed_indices.push(idx);
                    true
                },
            );
        if !reusable {
            let mut view = Self::build(
                files,
                gaps,
                self.preserving_decorators.clone(),
                protocol_config,
            );
            view.checkout.clone_from(&self.checkout);
            view.qualified_config_names = self.qualified_config_names;
            return view;
        }
        let config_changed = self.protocol_config != protocol_config;
        let mut next = Self {
            files,
            timings: Map::new(),
            gaps: self.gaps.clone(),
            incoming_gaps: self.incoming_gaps.clone(),
            base_gaps: self.base_gaps.clone(),
            analysis_gaps: self.analysis_gaps.clone(),
            export_gaps_span: self.export_gaps_span,
            base_obligations: self.base_obligations.clone(),
            defs: self.defs.clone(),
            aliases: self.aliases.clone(),
            module_exports: self.module_exports.clone(),
            module_defaults: self.module_defaults.clone(),
            resolved_kinds: self.resolved_kinds.clone(),
            resolved_conventions: self.resolved_conventions.clone(),
            resolved_externals: self.resolved_externals.clone(),
            globs: self.globs.clone(),
            external_blanket_methods: self.external_blanket_methods.clone(),
            impl_owners: self.impl_owners.clone(),
            impl_contracts: self.impl_contracts.clone(),
            trait_impl_methods: self.trait_impl_methods.clone(),
            indirect: self.indirect.clone(),
            bases: self.bases.clone(),
            linearizations: self.linearizations.clone(),
            packages: self.packages.clone(),
            callables: self.callables.clone(),
            values: self.values.clone(),
            members: self.members.clone(),
            extension_methods: self.extension_methods.clone(),
            opened_classes: self.opened_classes.clone(),
            public_names: self.public_names.clone(),
            parts: self.parts.clone(),
            named: self.named.clone(),
            included: self.included.clone(),
            obligations: self.obligations.clone(),
            providers: self.providers.clone(),
            protocols: self.protocols.clone(),
            protocol_config,
            protocol_roles: self.protocol_roles.clone(),
            structural_matches: self.structural_matches.clone(),
            bound_pairs: self.bound_pairs.clone(),
            excluded_pairs: self.excluded_pairs.clone(),
            pending_protocol_matches: self.pending_protocol_matches.clone(),
            preserving_decorators: self.preserving_decorators.clone(),
            spellings: self.spellings.clone(),
            transfer_names: self.transfer_names.clone(),
            role_names: self.role_names.clone(),
            transfer_slots: self.transfer_slots.clone(),
            file_transfers: self.file_transfers.clone(),
            paths: self.paths.clone(),
            idioms: self.idioms.clone(),
            checkout: self.checkout.clone(),
            qualified_config_names: self.qualified_config_names,
        };
        let mut transfers_changed = false;
        let mut transfer_pairs_changed = false;
        let mut gaps_changed = false;
        if !changed_indices.is_empty() {
            let fresh_export_gaps = next.package_export_gaps();
            let (start, end) = next.export_gaps_span;
            if next.base_gaps[start..end] != fresh_export_gaps[..] {
                let fresh_len = fresh_export_gaps.len();
                Arc::make_mut(&mut next.base_gaps).splice(start..end, fresh_export_gaps);
                next.export_gaps_span = (start, start + fresh_len);
                gaps_changed = true;
            }
        }
        if !changed_indices.is_empty() && !next.protocol_roles.is_empty() {
            let mut updated = Vec::with_capacity(changed_indices.len());
            for &idx in &changed_indices {
                let path = &next.paths[idx];
                let fresh = next.scan_file_transfers(
                    path,
                    &next.files[path],
                    &next.protocol_roles,
                    &next.transfer_slots,
                    &next.transfer_names,
                    &next.role_names,
                );
                let prev = &self.file_transfers[idx];
                if fresh.0 != prev.0 {
                    transfers_changed = true;
                    let old_pairs: Set<(&str, &str)> = prev
                        .0
                        .iter()
                        .map(|(p, r, _)| (p.as_str(), r.as_str()))
                        .collect();
                    let new_pairs: Set<(&str, &str)> = fresh
                        .0
                        .iter()
                        .map(|(p, r, _)| (p.as_str(), r.as_str()))
                        .collect();
                    if old_pairs != new_pairs {
                        transfer_pairs_changed = true;
                    }
                }
                if fresh.1 != prev.1 {
                    gaps_changed = true;
                }
                updated.push((idx, fresh));
            }
            if transfers_changed || gaps_changed {
                let table = Arc::make_mut(&mut next.file_transfers);
                for (idx, fresh) in updated {
                    table[idx] = fresh;
                }
            }
        }
        if transfer_pairs_changed || config_changed {
            next.assemble_obligations();
        } else {
            if transfers_changed {
                // Only site indices shifted inside unchanged (provider, role) pairs:
                // refresh those transfer witnesses in place without re-running protocol analysis.
                let changed_set: Set<usize> = changed_indices.iter().copied().collect();
                let mut obs = (*next.obligations).clone();
                for witnesses in obs.values_mut() {
                    witnesses.retain(|w| !matches!(w, Witness::Transfer { file, .. } if changed_set.contains(file)));
                }
                for &file in &changed_indices {
                    for (t, r, site) in &next.file_transfers[file].0 {
                        let Some(members) = next.protocol_roles.get(r) else {
                            continue;
                        };
                        let witness = Witness::Transfer { file, site: *site };
                        for k in next.providers.get(t).into_iter().flatten() {
                            if next.protocols.contains(k) {
                                continue;
                            }
                            for role in members.values() {
                                next.bind_role_member(&mut obs, k, role, Some(&witness));
                            }
                        }
                    }
                }
                // Keep witness order identical to `assemble_obligations`:
                // base (inheritance/convention/external), then transfers in (file, site) order,
                // then explicit comment/declared/structural witnesses.
                for witnesses in obs.values_mut() {
                    witnesses.sort_by_key(|w| match w {
                        Witness::Inheritance(_) | Witness::Convention | Witness::External => {
                            (0_u8, 0, 0)
                        }
                        Witness::Transfer { file, site } => (1_u8, *file, *site),
                        Witness::Declared | Witness::Comment { .. } | Witness::Structural(_) => {
                            (2_u8, 0, 0)
                        }
                    });
                }
                next.obligations = Arc::new(obs);
            }
            if gaps_changed {
                let mut rebuilt = (*next.base_gaps).clone();
                for (_, gap) in next.file_transfers.iter() {
                    rebuilt.extend(gap.clone());
                }
                rebuilt.extend(next.analysis_gaps.iter().cloned());
                next.gaps = rebuilt;
            }
        }
        next
    }

    /// Build a complete view over linked checkout files, resolving cross-file aliases,
    /// class/trait hierarchies, indirect hooks, and contract obligations.
    ///
    /// Uses Rayon's global thread pool when scanning per-file transfers. This establishes
    /// which implementations owe which contracts, but never judges whether an implementation
    /// actually honors its contract. After building, set query options (`idioms`, `checkout`,
    /// `qualified_config_names`) on the returned `View`.
    ///
    /// Args:
    /// - `files`: Complete set of linked files in sorted checkout path order.
    /// - `gaps`: Discovery and linking failures to carry forward into `View::gaps`.
    /// - `preserving_decorators`: Qualified decorators trusted to leave return annotations intact.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for this view.
    ///
    /// Returns:
    /// An indexed view containing any additional syntax, duplicate-definition, hierarchy,
    /// export, and budget gaps. When two files define the same qualified ID, a gap is
    /// recorded and the last entry in path order wins.
    pub fn build(
        files: Files,
        mut gaps: Vec<Value>,
        preserving_decorators: Set<String>,
        protocol_config: ProtocolConfig,
    ) -> Self {
        let now = std::time::Instant::now();
        let incoming_gaps = Arc::new(gaps.clone());
        let mut defs = Map::new();
        let mut aliases = Map::new();
        let mut module_exports = Map::new();
        let mut module_defaults = Map::new();
        let mut alternatives = Map::new();
        let paths = Arc::new(files.keys().cloned().collect());
        for (path, file) in &files {
            let f = &file.facts;
            for cause in &f.gaps {
                gaps.push(json!({"path":path,"cause":cause}));
            }
            for (idx, u) in f.units.iter().enumerate() {
                let id = join(&file.module, &u.name);
                if defs.insert(id.clone(), (path.clone(), idx)).is_some() {
                    gaps.push(json!({"path":path,"cause":"duplicate definition","id":id}));
                }
            }
            exports::collect(
                path,
                file,
                &mut aliases,
                &mut module_exports,
                &mut module_defaults,
                &mut alternatives,
            );
        }
        let tables = scoping::index(&files, &mut aliases, &mut alternatives);
        let by_name = by_name::index(&files);
        let mut v = Self {
            files,
            gaps,
            incoming_gaps,
            base_gaps: Arc::default(),
            analysis_gaps: Arc::default(),
            export_gaps_span: (0, 0),
            base_obligations: Arc::default(),
            defs: Arc::new(defs),
            aliases: Arc::new(aliases),
            module_exports: Arc::new(module_exports),
            module_defaults: Arc::new(module_defaults),
            resolved_kinds: Arc::default(),
            resolved_conventions: Arc::default(),
            resolved_externals: Arc::default(),
            globs: Map::new(),
            external_blanket_methods: Set::new(),
            impl_owners: Arc::default(),
            impl_contracts: Arc::default(),
            trait_impl_methods: Arc::default(),
            indirect: Arc::default(),
            bases: Arc::default(),
            linearizations: Arc::default(),
            packages: Arc::new(tables.packages),
            callables: Arc::new(tables.callables),
            values: Arc::new(tables.values),
            members: Arc::new(tables.members),
            extension_methods: Arc::new(tables.extension_methods),
            opened_classes: Arc::default(),
            public_names: Arc::default(),
            parts: Arc::new(tables.parts),
            named: Arc::new(by_name.named),
            included: Arc::new(by_name.included),
            obligations: Arc::default(),
            providers: Arc::default(),
            protocols: Set::new(),
            protocol_config,
            protocol_roles: Arc::default(),
            structural_matches: Arc::default(),
            bound_pairs: Arc::default(),
            excluded_pairs: Arc::default(),
            pending_protocol_matches: Arc::default(),
            preserving_decorators,
            spellings: Arc::default(),
            transfer_names: Set::new(),
            role_names: Set::new(),
            transfer_slots: Arc::default(),
            file_transfers: Arc::default(),
            paths,
            timings: Map::new(),
            idioms: vec![],
            checkout: std::path::PathBuf::new(),
            qualified_config_names: false,
        };
        v.index_opened_classes();
        for (n, (p, i)) in v.defs.iter() {
            let f = &v.files[p];
            let u = &f.facts.units[*i];
            if u.kind == "class" {
                let written = u.bases.iter();
                let b = written
                    .map(|s| {
                        let args = types::generic(s).map(|(_, args)| types::parts(args, ',').len());
                        v.type_name(f, parent(&u.name), bare(s), args.unwrap_or(0))
                    })
                    .chain(v.shared_declaration(f, u))
                    .collect();
                Arc::make_mut(&mut v.bases).insert(n.clone(), b);
            }
        }
        for ids in v.parts.values() {
            // Each part of a class has the base classes that any of them names.
            let mut all: Vec<String> = vec![];
            for base in ids.iter().filter_map(|id| v.bases.get(id)).flatten() {
                if !all.contains(base) {
                    all.push(base.clone());
                }
            }
            let bases = Arc::make_mut(&mut v.bases);
            bases.extend(ids.iter().map(|id| (id.clone(), all.clone())));
        }
        // Promote runtime generic class aliases (e.g. `StrQueue = ChangeQueue[str]`)
        // into value aliases so importing and calling `StrQueue()` resolves to `ChangeQueue`.
        // Checking `facts.types` skips type-only aliases (`type Alias = Generic[T]`) that
        // cannot be instantiated as runtime values.
        let mut generic_aliases = vec![];
        for file in v.files.values() {
            for (name, rhs) in &file.facts.type_aliases {
                if !file.facts.types.contains_key(name) {
                    continue;
                }
                if let Some((base, _)) = types::generic(rhs) {
                    let class_id = v.resolve(file, parent(name), base);
                    if v.bases.contains_key(&class_id) {
                        let key = join(&file.module, name);
                        if !v.aliases.contains_key(&key) {
                            generic_aliases.push((key, class_id));
                        }
                    }
                }
            }
        }
        if !generic_aliases.is_empty() {
            Arc::make_mut(&mut v.aliases).extend(generic_aliases);
        }
        // Populate expanded Rust glob targets (`use foo::*;` -> `"foo.*"`) before
        // `link_impls` so cross-file `impl Trait for Type` blocks resolve through globs.
        for (path, file) in &v.files {
            if !file.language.is_rust() {
                continue;
            }
            for (name, raw) in &file.facts.imports {
                if last(name) != "*" {
                    continue;
                }
                let entries: Vec<&str> = if let Some(alts) = file.facts.alternatives.get(name) {
                    alts.iter().map(String::as_str).collect()
                } else {
                    vec![raw.as_str()]
                };
                let mut resolved = Vec::new();
                for entry in entries {
                    if let Some(base) =
                        relative_in(file, path, parent(name), entry).strip_suffix(".*")
                    {
                        let expanded = v.expand(base);
                        let target = if expanded == "?" {
                            base.to_owned()
                        } else {
                            expanded
                        };
                        if !resolved.contains(&target) {
                            resolved.push(target);
                        }
                    }
                }
                if !resolved.is_empty() {
                    v.globs.insert(join(&file.module, name), resolved);
                }
            }
        }
        v.link_impls();
        let conditional = v.index_exports(&alternatives);
        v.index_scoped_spellings();
        v.timings.insert("tables", now.elapsed().as_micros());
        // Rust `impl` blocks can appear in any order across files, so a type implementing
        // both `Super` and `Sub: Super` can end up with `bases = [Super, Sub]`. That order
        // conflicts with `Sub`'s own C3 order `[Sub, Super]`. Dropping any direct base already
        // reachable through another direct base keeps C3 linearization order-independent.
        let mut reduced = Map::new();
        for (class, bases) in v.bases.iter().filter(|(_, b)| b.len() > 1) {
            if v.files[&v.defs[class].0].language.is_rust() {
                let mut direct = bases.clone();
                direct.retain(|b| {
                    !bases
                        .iter()
                        .any(|other| b != other && v.ancestors(other).contains(b))
                });
                reduced.insert(class.clone(), direct);
            }
        }
        if !reduced.is_empty() {
            Arc::make_mut(&mut v.bases).extend(reduced);
        }
        // Python structural protocols require resolved `typing.Protocol` or
        // `typing_extensions.Protocol` (never `asyncio.Protocol`), whereas TypeScript
        // interfaces and object-type aliases carry synthetic `"Protocol"` directly.
        v.protocols = v
            .bases
            .iter()
            .filter(|(id, bases)| {
                let Some((p, _)) = v.defs.get(*id) else {
                    return false;
                };
                let lang = v.files[p].language;
                if lang.is_python() {
                    bases.iter().any(|b| {
                        matches!(
                            v.library_name(b),
                            Some("typing.Protocol" | "typing_extensions.Protocol")
                        )
                    })
                } else if lang.is_js_ts() {
                    bases.iter().any(|b| b == "Protocol")
                } else {
                    false
                }
            })
            .map(|(id, _)| id.clone())
            .collect();
        let mut orders = Map::new();
        for class in v.bases.keys() {
            if linearize(class, &v.bases, &v.parts, &mut orders, 0).is_none() {
                let is_scoped = v.files[&v.defs[class].0].facts.scoping.is_some();
                if is_scoped && let Some(order) = subclasses_first(class, &v.bases, &v.parts) {
                    orders.insert(class.clone(), order);
                    continue;
                }
                v.gaps.push(json!({"path":v.defs[class].0,"cause":"cyclic, inconsistent or excessively deep hierarchy","class":class}));
            }
        }
        v.linearizations = Arc::new(orders);
        v.refine_python_units();
        v.indirect = Arc::new(indirect::Indirect::collect(&v, conditional));
        let timer = std::time::Instant::now();
        v.collect_obligations();
        v.timings.insert("obligations", timer.elapsed().as_micros());
        v
    }

    /// Post-link refinement of Python method kinds (`"get"`, `"set"`, `"delete"`) using
    /// resolved cross-file decorators and class hierarchies.
    ///
    /// Runs after aliases, `bases`, and `linearizations` are ready so 1-hop re-exported
    /// decorators (`from compat import cached_property`) and inherited property accessors
    /// (`@Base.item.setter`, `@MidBase.item.setter`) resolve cleanly without mutating shared
    /// `Arc<Facts>` or guessing from unlinked import names.
    fn refine_python_units(&mut self) {
        let mut getters = Map::new();
        // Pass 1: recognize `@property` / `@builtins.property` / `@functools.cached_property`
        // (including cross-file re-exports).
        for (id, (path, idx)) in self.defs.iter() {
            let file = &self.files[path];
            if !file.language.is_python() {
                continue;
            }
            let u = &file.facts.units[*idx];
            if u.kind != "method" || u.decorators.is_empty() {
                continue;
            }
            for dec in &u.decorators {
                let resolved = self.resolve(file, parent(&u.name), dec);
                if matches!(
                    self.library_name(&resolved).unwrap_or(&resolved),
                    "property" | "builtins.property" | "functools.cached_property"
                ) {
                    getters.insert(id.clone(), "get");
                    break;
                }
            }
        }
        if !getters.is_empty() {
            Arc::make_mut(&mut self.resolved_kinds).extend(getters);
        }
        // Pass 2: recognize `@<prop>.setter`, `@<prop>.deleter`, and `@<prop>.getter` when
        // `<prop>` resolves to an indexed property getter on this class, an ancestor, or a
        // referenced class (`@Base.prop.setter`), or to an accessor of this class. An accessor
        // found in one round can be the `<prop>` of another, so repeat until none is added.
        loop {
            let mut accessors = Map::new();
            for (id, (path, idx)) in self.defs.iter() {
                let file = &self.files[path];
                if !file.language.is_python() {
                    continue;
                }
                let u = &file.facts.units[*idx];
                if self.unit_kind(id) != Some("method") || u.decorators.is_empty() {
                    continue;
                }
                let scope = parent(&u.name);
                let owner_class = self.declaring_type(id);
                // A read skips a setter or deleter, but `@x.deleter` can follow `@Base.x.setter`.
                let own_accessor = |name: &str| {
                    let prefix = join(owner_class, name);
                    self.defs
                        .range(prefix.clone()..)
                        .map(|(n, _)| n)
                        .take_while(|n| n.starts_with(&prefix))
                        .any(|n| {
                            parent(n) == owner_class
                                && last(n) == name
                                && matches!(self.unit_kind(n), Some("get" | "set" | "delete"))
                        })
                };
                for dec in &u.decorators {
                    let Some((base, suffix)) = dec.rsplit_once('.') else {
                        continue;
                    };
                    let target_kind = match suffix {
                        "setter" => "set",
                        "deleter" => "delete",
                        "getter" => "get",
                        _ => continue,
                    };
                    let is_prop_ref = if let Some((owner_expr, prop_name)) = base.rsplit_once('.') {
                        let owner_id = self.resolve(file, scope, owner_expr);
                        self.readable_member(&owner_id, prop_name)
                            .is_some_and(|mid| self.unit_kind(&mid) == Some("get"))
                            || self.defs.get(&owner_id).is_some_and(|(op, oi)| {
                                let of = &self.files[op].facts;
                                let oclass = &of.units[*oi].name;
                                of.types.get(&join(oclass, prop_name)).is_some_and(|vals| {
                                    vals.iter().any(|v| {
                                        v.strip_prefix('=')
                                            .and_then(|e| e.split_once('(').map(|p| p.0))
                                            .is_some_and(|cal| {
                                                let r = self.resolve(&self.files[op], oclass, cal);
                                                matches!(
                                                    self.library_name(&r).unwrap_or(&r),
                                                    "property" | "builtins.property"
                                                )
                                            })
                                    })
                                })
                            })
                    } else {
                        own_accessor(base)
                            || self
                                .readable_member(owner_class, base)
                                .is_some_and(|mid| self.unit_kind(&mid) == Some("get"))
                            || self.unit_kind(&self.resolve(file, scope, base)) == Some("get")
                            || file
                                .facts
                                .types
                                .get(&join(scope, base))
                                .is_some_and(|vals| {
                                    vals.iter().any(|v| {
                                        v.strip_prefix('=')
                                            .and_then(|e| e.split_once('(').map(|p| p.0))
                                            .is_some_and(|cal| {
                                                let r = self.resolve(file, scope, cal);
                                                matches!(
                                                    self.library_name(&r).unwrap_or(&r),
                                                    "property" | "builtins.property"
                                                )
                                            })
                                    })
                                })
                    };
                    if is_prop_ref {
                        accessors.insert(id.clone(), target_kind);
                        break;
                    }
                }
            }
            if accessors.is_empty() {
                break;
            }
            Arc::make_mut(&mut self.resolved_kinds).extend(accessors);
        }
    }

    /// Return the effective declaration kind for `id`, including post-link Python decorator
    /// refinements (`@property`, `@cached_property`, `@Base.prop.setter`).
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// Effective kind (`"module"`, `"class"`, `"function"`, `"method"`, `"get"`, `"set"`,
    /// `"delete"`), or `None` if `id` is absent from `defs`.
    pub(super) fn unit_kind(&self, id: &str) -> Option<&'static str> {
        self.resolved_kinds
            .get(id)
            .copied()
            .or_else(|| self.unit(id).map(|u| u.kind))
    }

    /// Return the effective language-wide convention contract for `id`, combining adapter
    /// conventions on `Unit::convention` with post-link Rust standard trait conventions.
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// Convention contract ID (e.g. `"convention.__iter__"` or `"std.fmt.Display.fmt"`),
    /// or `None` when `id` is not governed by a language-wide convention.
    pub(super) fn unit_convention(&self, id: &str) -> Option<&str> {
        self.resolved_conventions
            .get(id)
            .map(String::as_str)
            .or_else(|| self.unit(id).and_then(|u| u.convention.as_deref()))
    }
    /// Return the type that supplies a method. An out-of-line implementation
    /// keeps its source ID even if the receiver was imported under another name.
    ///
    /// Args:
    /// - `id`: Source-qualified declaration ID.
    ///
    /// Returns:
    /// Linked receiver type or the lexical parent for an ordinary declaration.
    fn declaring_type<'a>(&'a self, id: &'a str) -> &'a str {
        self.impl_owners
            .get(id)
            .map_or_else(|| parent(id), String::as_str)
    }
    /// Look up an indexed declaration without suffix matching or alias expansion.
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// The unit in this view, or `None` if absent.
    pub fn unit(&self, id: &str) -> Option<&Unit> {
        let (p, i) = self.defs.get(id)?;
        self.files[p].facts.units.get(*i)
    }
    /// Supply the evidence a reviewer needs to read a definition in context.
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// Path, file hash, unit and immediate enclosing class, or JSON null if absent.
    pub fn describe(&self, id: &str) -> Value {
        let Some((p, _)) = self.defs.get(id) else {
            return Value::Null;
        };
        let enclosing = self
            .unit(self.declaring_type(id))
            .filter(|u| u.kind == "class");
        let mut unit_json = json!(self.unit(id));
        if let Some(obj) = unit_json.as_object_mut() {
            if let Some(&kind) = self.resolved_kinds.get(id) {
                obj.insert("kind".into(), json!(kind));
            }
            if let Some(conv) = self.resolved_conventions.get(id)
                && !obj.contains_key("convention")
            {
                obj.insert("convention".into(), json!(conv));
            }
        }
        json!({"id":id,"path":p,"content_hash":self.files[p].hash,"unit":unit_json,"enclosing_class":enclosing})
    }
    /// Serialize the review units of one indexed file with post-link `kind` and
    /// `convention` refinements applied (matching [`View::describe`]).
    ///
    /// Args:
    /// - `path`: Checkout-relative path present in `self.files`.
    ///
    /// Returns:
    /// JSON array elements for every unit in `path`, or an empty vector if absent.
    pub fn outline_units(&self, path: &str) -> Vec<Value> {
        let Some(f) = self.files.get(path) else {
            return Vec::new();
        };
        f.facts
            .units
            .iter()
            .zip(unit_rows(&f.facts))
            .map(|(u, mut unit_json)| {
                let id = join(&f.module, &u.name);
                if let Some(obj) = unit_json.as_object_mut() {
                    if let Some(&kind) = self.resolved_kinds.get(&id) {
                        obj.insert("kind".into(), json!(kind));
                    }
                    if let Some(conv) = self.resolved_conventions.get(&id)
                        && !obj.contains_key("convention")
                    {
                        obj.insert("convention".into(), json!(conv));
                    }
                }
                unit_json
            })
            .collect()
    }
    /// Walk one step outward in lexical scope.
    ///
    /// In Python (LEGB), methods and nested functions inside a class body do not close
    /// over class-scope attributes, so bare-name lookups skip enclosing class namespaces
    /// straight to the outer function or module.
    ///
    /// Args:
    /// - `f`: File whose language determines lexical scoping rules.
    /// - `scope`: Current file-local lexical scope name.
    ///
    /// Returns:
    /// Next enclosing scope name, or `""` once module scope is reached.
    fn outer<'a>(&self, f: &File, scope: &'a str) -> &'a str {
        let mut next = parent(scope);
        if f.language.is_python() {
            while !next.is_empty() && self.bases.contains_key(&join(&f.module, next)) {
                next = parent(next);
            }
        }
        next
    }

    /// Resolve an expression's name, allowing local values to shadow imports.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-relative scope where lookup starts.
    /// - `n`: A name or dotted expression.
    ///
    /// Returns:
    /// Expanded spelling, possibly external or `?`. Check `defs` for a definition.
    fn resolve(&self, f: &File, scope: &str, n: &str) -> String {
        self.resolve_name(f, scope, n, false)
    }

    /// Resolve the first component in the appropriate namespace and retain
    /// any suffix. In Rust, `let id = id::new()` still calls the imported module.
    ///
    /// Args:
    /// - `f`: File in which the name occurs.
    /// - `scope`: Starting scope, relative to the file.
    /// - `n`: Name, including any Rust module prefix.
    /// - `qualified_path`: Whether to ignore local values when resolving a module or type path.
    ///
    /// Returns:
    /// The resolved spelling, an external name or `?` for an ambiguous alias.
    fn resolve_name(&self, f: &File, mut scope: &str, n: &str, qualified_path: bool) -> String {
        if f.facts.scoping.is_some() {
            return self.scoped_name(f, scope, n);
        }
        let is_rs = f.language.is_rust();
        if n.starts_with('.') && is_rs {
            return self.expand(&relative_in(f, &self.defs[&f.module].0, scope, n));
        }
        if let Some(rest) = n.strip_prefix("crate.")
            && let Some(root) = f.links.get("crate")
        {
            return self.expand(&join(root, rest));
        }
        let first = n.split('.').next().unwrap_or("");
        loop {
            let local = join(scope, first);
            let id = join(&f.module, &local);
            if self.defs.contains_key(&id)
                || self.aliases.contains_key(&id)
                || f.facts.type_aliases.contains_key(&local)
                || (!qualified_path && f.facts.types.contains_key(&local))
            {
                return self.expand_from(Some(&f.module), &join(&f.module, &join(scope, n)));
            }
            if is_rs
                && let Some(matched) = self.resolve_glob_name(f, scope, first, n, qualified_path)
            {
                return matched;
            }
            if scope.is_empty()
                || (is_rs
                    && self
                        .unit(&join(&f.module, scope))
                        .is_some_and(|u| u.kind == "module"))
            {
                break;
            }
            scope = self.outer(f, scope);
        }
        if f.links.contains_key("crate")
            && let Some(root) = f.links.get(first)
            && let Some((_, suffix)) = n.split_once('.')
        {
            return self.expand(&join(root, suffix));
        }
        if self.defs.contains_key(n) {
            n.into()
        } else {
            self.expand(n)
        }
    }

    /// Search Rust glob imports (`use foo::*;`) active in `scope`, following transitive
    /// glob re-exports (`pub use bar::*;`). One lookup visits at most 64 modules in total,
    /// the direct globs included, and ignores the rest.
    ///
    /// Args:
    /// - `f`: File in which the lookup occurs.
    /// - `scope`: File-local lexical scope whose glob imports to inspect.
    /// - `first`: Leading segment of `n`.
    /// - `n`: Written dotted name being resolved.
    /// - `qualified_path`: True when local values should be ignored.
    ///
    /// Returns:
    /// Unique resolved target if found in indexed globs, `"?"` when ambiguous or shadowed by
    /// an unindexed external glob (except explicit crate/stdlib/linked roots), else `None`.
    fn resolve_glob_name(
        &self,
        f: &File,
        scope: &str,
        first: &str,
        n: &str,
        qualified_path: bool,
    ) -> Option<String> {
        let initial = self.globs.get(&join(&f.module, &join(scope, "*")))?;
        let mut queue: Vec<String> = initial.clone();
        let mut visited: Set<String> = Set::new();
        let mut matches: Set<String> = Set::new();
        let mut has_unindexed = false;
        let mut hops = 0_usize;
        while let Some(glob_mod) = queue.pop() {
            if !visited.insert(glob_mod.clone()) || hops >= 64 {
                continue;
            }
            hops += 1;
            let indexed = self.defs.contains_key(&glob_mod)
                || self.files.values().any(|other| other.module == glob_mod);
            if !indexed {
                has_unindexed = true;
                continue;
            }
            let cand = join(&glob_mod, first);
            let exists = self.defs.contains_key(&cand)
                || self.aliases.contains_key(&cand)
                || self.defs.get(&glob_mod).is_some_and(|(p, i)| {
                    let mf = &self.files[p].facts;
                    let mod_local = &mf.units[*i].name;
                    let key = join(mod_local, first);
                    mf.type_aliases.contains_key(&key)
                        || (!qualified_path && mf.types.contains_key(&key))
                });
            if exists {
                matches.insert(self.expand(&join(&glob_mod, n)));
            }
            if let Some(nested) = self.globs.get(&join(&glob_mod, "*")) {
                queue.extend(nested.iter().cloned());
            }
        }
        if matches.len() == 1 {
            return matches.into_iter().next();
        }
        if matches.len() > 1 {
            return Some("?".into());
        }
        if has_unindexed
            && !matches!(first, "crate" | "std" | "core" | "alloc")
            && !f.links.contains_key(first)
            && !self.defs.contains_key(n)
        {
            return Some("?".into());
        }
        None
    }

    /// Find the nearest type evidence for a variable or field.
    ///
    /// Args:
    /// - `f`: File holding the lexical bindings.
    /// - `scope`: Starting lexical name relative to the file.
    /// - `n`: Whole spelling to look up, including any field suffix.
    ///
    /// Returns:
    /// The local key and candidate types, or `None` if no scope binds it.
    fn binding<'a>(
        &self,
        f: &'a File,
        mut scope: &str,
        n: &str,
    ) -> Option<(&'a String, &'a Vec<String>)> {
        let is_rs = f.language.is_rust();
        loop {
            let key = join(scope, n);
            if let Some(pair) = f.facts.types.get_key_value(&key) {
                return Some(pair);
            }
            if scope.is_empty()
                || (is_rs
                    && self
                        .unit(&join(&f.module, scope))
                        .is_some_and(|u| u.kind == "module"))
            {
                return None;
            }
            scope = self.outer(f, scope);
        }
    }

    /// Find the enclosing class ID around `scope` (walking past nested functions, lambdas,
    /// and comprehensions).
    ///
    /// Args:
    /// - `f`: File containing `scope`.
    /// - `scope`: Starting file-local scope string.
    ///
    /// Returns:
    /// Qualified class ID, or `""` when `scope` is not inside a class.
    fn enclosing_class(&self, f: &File, mut scope: &str) -> String {
        while !scope.is_empty() {
            let cand = join(&f.module, scope);
            if self.bases.contains_key(&cand) {
                return cand;
            }
            scope = parent(scope);
        }
        String::new()
    }

    /// Resolve `super()` / `super` / `super(Cls, obj)` to every next base class in any known
    /// linearization of the enclosing (or specified) class and its subclasses (cooperative MRO).
    ///
    /// Args:
    /// - `f`: File containing the `super` expression.
    /// - `scope`: Lexical scope of the expression.
    /// - `expr`: Normalized expression text without whitespace.
    ///
    /// Returns:
    /// Candidate base class IDs when `expr` is a `super` form, otherwise `None`. The list is
    /// `["?"]` when no class encloses `scope`, the class is not indexed, or no base is known.
    pub(super) fn super_candidates(
        &self,
        f: &File,
        scope: &str,
        expr: &str,
    ) -> Option<Vec<String>> {
        let start_class = if expr == "super()" || expr == "super" {
            self.enclosing_class(f, scope)
        } else {
            let inner = expr
                .strip_prefix("super(")
                .and_then(|s| s.strip_suffix(')'))?;
            let args = types::parts(inner, ',');
            let first = args.first().copied()?.trim();
            if first.is_empty() {
                self.enclosing_class(f, scope)
            } else {
                self.resolve(f, scope, first)
            }
        };
        if start_class.is_empty() || !self.bases.contains_key(&start_class) {
            return Some(vec!["?".into()]);
        }
        let mut out = vec![];
        let mut push_from = |receiver: &str| {
            if let Some(order) = self.linearizations.get(receiver)
                && let Some(pos) = order.iter().position(|c| c == &start_class)
            {
                for base in &order[pos + 1..] {
                    if !out.contains(base) {
                        out.push(base.clone());
                    }
                }
            }
        };
        push_from(&start_class);
        for provider in self.providers.get(&start_class).into_iter().flatten() {
            push_from(provider);
        }
        if out.is_empty()
            && let Some(direct) = self.bases.get(&start_class)
        {
            out.extend(direct.iter().cloned());
        }
        Some(if out.is_empty() {
            vec!["?".into()]
        } else {
            out
        })
    }

    /// Look up type/initializer evidence for a local name, enclosing-method `self.<field>`,
    /// or imported/module-level typed global variable.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local lexical scope at the site.
    /// - `expr`: Local identifier, `self.<field>`, or imported/module-global spelling.
    ///
    /// Returns:
    /// Matching binding key and its recorded type/initializer entries, if any.
    fn value_binding<'a>(
        &'a self,
        f: &'a File,
        scope: &str,
        expr: &str,
    ) -> Option<(&'a String, &'a Vec<String>)> {
        if let Some(pair) = self.binding(f, scope, expr) {
            return Some(pair);
        }
        if let Some(field) = expr.strip_prefix("self.")
            && !field.contains('.')
        {
            let class_id = self.enclosing_class(f, scope);
            if !class_id.is_empty() {
                for owner in self.ancestors(&class_id).iter() {
                    if let Some((path, i)) = self.defs.get(owner) {
                        let owner_file = &self.files[path];
                        let owner_name = &owner_file.facts.units[*i].name;
                        if let Some(pair) = owner_file
                            .facts
                            .types
                            .get_key_value(&join(owner_name, field))
                        {
                            return Some(pair);
                        }
                    }
                }
            }
        }
        let resolved = self.resolve(f, scope, expr);
        if let Some((path, i)) = self.defs.get(parent(&resolved)) {
            let decl_file = &self.files[path];
            let decl_scope = &decl_file.facts.units[*i].name;
            if let Some(pair) = decl_file
                .facts
                .types
                .get_key_value(&join(decl_scope, last(&resolved)))
            {
                return Some(pair);
            }
        }
        None
    }

    /// Check whether a local binding in `f` at `scope` is conditionally shadowed by an import
    /// of the same name at that variable's declaring scope.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local lexical scope at the site.
    /// - `expr`: Identifier expression to check.
    ///
    /// Returns:
    /// True if an import overlaps with the resolved binding of `expr`.
    fn import_shadows_binding(&self, f: &File, scope: &str, expr: &str) -> bool {
        if expr.contains('.') {
            return false;
        }
        if let Some((key, _)) = self.binding(f, scope, expr) {
            return f.facts.imports.contains_key(key) || f.facts.alternatives.contains_key(key);
        }
        false
    }
    /// Determine member precedence. When a C3 order isn't available,
    /// fall back to left-to-right depth-first order with duplicates removed.
    ///
    /// Args:
    /// - `c`: Qualified class or leaf type name.
    ///
    /// Returns:
    /// Borrowed precomputed linearization when available, or a computed ancestor list.
    fn ancestors(&self, c: &str) -> Cow<'_, [String]> {
        if let Some(order) = self.linearizations.get(c) {
            return Cow::Borrowed(order.as_slice());
        }
        let mut todo = vec![c.to_string()];
        let mut result = vec![];
        while let Some(n) = todo.pop() {
            if result.contains(&n) {
                continue;
            }
            if let Some(b) = self.bases.get(&n) {
                todo.extend(b.iter().rev().cloned());
            }
            todo.extend(self.parts.get(&n).into_iter().flatten().cloned());
            result.push(n);
        }
        Cow::Owned(result)
    }
    /// Find the declaration a lookup on a type selects before distinguishing accessors.
    ///
    /// Args:
    /// - `c`: Qualified receiver class.
    /// - `m`: Bare member name.
    ///
    /// Returns:
    /// First indexed ID in lookup order, or `None` even if a dynamic fallback exists.
    fn member(&self, c: &str, m: &str) -> Option<String> {
        self.ancestors(c)
            .iter()
            .map(|n| join(n, m))
            .map(|id| {
                if self.aliases.contains_key(&id) {
                    self.expand(&id)
                } else {
                    id
                }
            })
            .find(|id| self.defs.contains_key(id))
    }
    /// Find the member that a single `owner` itself declares or binds by an alias in its body,
    /// matching `target`'s name, static flag and, if `target` is an accessor, accessor kind
    /// (never walking further ancestors).
    ///
    /// Args:
    /// - `owner`: Qualified class or trait ID.
    /// - `target`: Reference declaration ID supplying member name, static flag and optional
    ///   accessor kind.
    ///
    /// Returns:
    /// ID of that member (for an alias, the ID of the definition it stands for), or `None`.
    fn own_corresponding(&self, owner: &str, target: &str) -> Option<String> {
        let name = last(target);
        let target_unit = self.unit(target);
        let target_static = target_unit.is_some_and(|u| u.is_static);
        let target_accessor = self
            .unit_kind(target)
            .filter(|k| matches!(*k, "get" | "set" | "delete"));
        let matches_candidate = |cand: &str| -> bool {
            let Some(u) = self.unit(cand) else {
                return false;
            };
            if u.is_static != target_static {
                return false;
            }
            match target_accessor {
                Some(kind) => self.unit_kind(cand) == Some(kind),
                None => true,
            }
        };
        let raw = join(owner, name);
        let id = if self.aliases.contains_key(&raw) {
            self.expand(&raw)
        } else {
            raw.clone()
        };
        if matches_candidate(&id) {
            return Some(id);
        }
        let prefix = format!("{raw}#");
        self.defs
            .range(prefix.clone()..)
            .take_while(|(n, _)| n.starts_with(&prefix))
            .find(|(n, _)| matches_candidate(n))
            .map(|(n, _)| n.clone())
    }

    /// Find the first readable member (`kind != "set" && kind != "delete"`) on `class` across
    /// its ancestors, skipping setter-before-getter declarations or setter-only subclass overrides.
    ///
    /// Args:
    /// - `class`: Qualified receiver class.
    /// - `m`: Bare member name.
    ///
    /// Returns:
    /// First non-mutating member ID in lookup order, or `None`.
    pub(super) fn readable_member(&self, class: &str, m: &str) -> Option<String> {
        let readable = |id: &str| {
            self.unit_kind(id)
                .is_some_and(|kind| !matches!(kind, "set" | "delete"))
        };
        for owner in self.ancestors(class).iter() {
            let raw = join(owner, m);
            let id = if self.aliases.contains_key(&raw) {
                self.expand(&raw)
            } else {
                raw.clone()
            };
            if readable(&id) {
                return Some(id);
            }
            let prefix = format!("{raw}#");
            if let Some((name, _)) = self
                .defs
                .range(prefix.clone()..)
                .take_while(|(n, _)| n.starts_with(&prefix))
                .find(|(n, _)| readable(n))
            {
                return Some(name.clone());
            }
        }
        None
    }

    /// Find the member on `class` that implements the same operation as `target`.
    ///
    /// Matches accessor kind (`"get"`, `"set"`, `"delete"`) and `is_static` namespace across
    /// `class`'s ancestors (scanning `#N` duplicate suffixes too, because getter/setter or
    /// static/instance declaration order can assign different suffixes in different classes).
    ///
    /// Args:
    /// - `class`: Qualified class to search.
    /// - `target`: Declaration ID supplying the member name, accessor kind, and static flag.
    ///
    /// Returns:
    /// First matching member ID in ancestor order, or `None` if not declared.
    fn corresponding(&self, class: &str, target: &str) -> Option<String> {
        for owner in self.ancestors(class).iter() {
            if let Some(id) = self.own_corresponding(owner, target) {
                return Some(id);
            }
        }
        None
    }

    /// Identify the exact evidence behind a reported use, including a module-owned
    /// use inside a declaration such as a decorator.
    ///
    /// Args:
    /// - `path`: Indexed path containing the site.
    /// - `s`: Site belonging to this file and owner table.
    ///
    /// Returns:
    /// JSON with the owner, file hash, byte range, inclusive one-based lines
    /// and zero-based UTF-8 byte columns. The end column is just past the use.
    /// The range distinguishes calls with the same starting line or receiver.
    fn location(&self, path: &str, s: &Site) -> Value {
        let f = &self.files[path];
        let line = |offset| f.facts.newlines.partition_point(|n| *n < offset) + 1;
        let first = line(s.start);
        let last = line(s.end.saturating_sub(1));
        let line_start = |n: usize| {
            if n == 1 {
                0
            } else {
                f.facts.newlines[n - 2] + 1
            }
        };
        let mut location = json!({"path":path,"content_hash":f.hash,"start":s.start,"end":s.end,
            "line":first,"column":s.start-line_start(first),
            "end_line":last,"end_column":s.end-line_start(last),
            "owner":join(&f.module,&f.facts.units[s.owner].name)});
        if s.owner == 0
            && let Some(unit) = f
                .facts
                .units
                .iter()
                .skip(1)
                .rev()
                .find(|u| u.start <= s.start && u.end >= s.end)
        {
            location["on_definition"] = json!(join(&f.module, &unit.name));
        }
        location
    }
    /// Collect all contract obligations from inheritance, language conventions, external
    /// traits, direct typed hand-overs, explicit protocol bindings, and structural matches.
    ///
    /// Runs once during [`View::build`] after class, alias, and linearization tables are
    /// ready. Snapshots `base_obligations` and `base_gaps`, computes per-file transfers,
    /// and finishes by calling [`View::assemble_obligations`]. Constructors (`__init__`,
    /// `__new__`, `constructor`) are excluded here because constructor contracts are checked
    /// at construction sites rather than inherited as polymorphic methods.
    fn collect_obligations(&mut self) {
        let timer = std::time::Instant::now();
        let mut obs = Obligations::new();
        let mut roles: protocols::Roles = Map::new();
        for (n, (path, i)) in self.defs.iter() {
            let u = &self.files[path].facts.units[*i];
            if let Some(contract) = self.files[path]
                .facts
                .external_contracts
                .get(&u.name)
                .or_else(|| self.resolved_externals.get(n))
            {
                obs.entry((n.clone(), contract.clone()))
                    .or_default()
                    .push(Witness::External);
            }
            if let Some(contract) = self.unit_convention(n) {
                obs.entry((n.clone(), contract.to_owned()))
                    .or_default()
                    .push(Witness::Convention);
                continue;
            }
            if self.files[path].facts.scoping.is_some() {
                // `collect_overrides` follows the overloads and written base classes.
                continue;
            }
            let c = self.declaring_type(n);
            if !self.bases.contains_key(c) {
                // Handle Rust `impl Trait for ExternalType` where the receiver type is not
                // defined in this checkout (so absent from `bases`), but the trait is local.
                if let Some(contract) = self.impl_contracts.get(n)
                    && let Some(d) = self.corresponding(contract, n)
                {
                    obs.entry((n.clone(), d))
                        .or_default()
                        .push(Witness::Inheritance(contract.clone()));
                }
                continue;
            }
            let m = last(n);
            if matches!(m, "__init__" | "__new__" | "constructor") {
                continue;
            }
            if self.protocols.contains(c) {
                let kind = self.unit_kind(n).unwrap_or(u.kind);
                roles.entry(c.into()).or_default().insert(
                    (m.into(), protocols::role_kind_key(kind)),
                    protocols::RoleDecl {
                        decl_id: n.clone(),
                        optional: u.optional,
                        attr_only: false,
                    },
                );
            }
            let own_contract = self.impl_contracts.get(n);
            // In Rust, inherent methods (`own_contract.is_none()`) never implement traits
            // via type inheritance; only explicit `impl Trait for Type` methods carry trait obligations.
            if own_contract.is_some() || !self.files[path].language.is_rust() {
                for base in self.ancestors(c).iter().skip(1) {
                    if let Some(contract) = own_contract
                        && !self.ancestors(contract).iter().any(|a| a == base)
                    {
                        continue;
                    }
                    if let Some(d) = self.corresponding(base, n)
                        && self.declaring_type(&d) == base
                    {
                        obs.entry((n.clone(), d))
                            .or_default()
                            .push(Witness::Inheritance(c.to_owned()));
                    }
                }
            }
        }
        // Register PEP 544 attribute-only fields (`name: str`) declared directly in protocol bodies.
        for role in &self.protocols {
            if let Some((path, idx)) = self.defs.get(role) {
                let facts = &self.files[path].facts;
                let local = &facts.units[*idx].name;
                let prefix = format!("{local}.");
                for key in facts
                    .types
                    .range(prefix.clone()..)
                    .map(|(k, _)| k)
                    .take_while(|k| k.starts_with(&prefix))
                {
                    let attr = &key[prefix.len()..];
                    if attr.is_empty() || attr.contains('.') {
                        continue;
                    }
                    let entry = roles.entry(role.clone()).or_default();
                    if !entry.keys().any(|(m, _)| m == attr) {
                        entry.insert(
                            (attr.to_owned(), "attr"),
                            protocols::RoleDecl {
                                decl_id: join(role, attr),
                                optional: false,
                                attr_only: true,
                            },
                        );
                    }
                }
            }
        }
        // Inherited protocols require their parent protocols' members as well.
        for role in &self.protocols {
            for parent_role in self.ancestors(role).iter().skip(1) {
                if let Some(parent_decls) = roles.get(parent_role).cloned() {
                    let entry = roles.entry(role.clone()).or_default();
                    for (key, decl) in parent_decls {
                        entry.entry(key).or_insert(decl);
                    }
                }
            }
        }
        // Multiple-inheritance mixin shadowing (e.g. Python `class C(Mixin, Base)`):
        // when `Mixin` and `Base` are unrelated but both define `save()`, `C`'s MRO picks
        // `Mixin.save` ahead of `Base.save`, so `Mixin.save` owes `Base.save`'s contract
        // on instances of `C`. Skip Rust because traits do not shadow each other via MRO.
        self.collect_overrides(&mut obs);
        self.collect_generated_overrides(&mut obs);
        for (c, bases) in self.bases.iter() {
            if bases.len() < 2
                || self.is_scoped(c)
                || self
                    .defs
                    .get(c)
                    .is_some_and(|(path, _)| self.files[path].language.is_rust())
            {
                continue;
            }
            let mut picked = Map::new();
            for a in self.ancestors(c).iter() {
                let prefix = format!("{a}.");
                for d in self
                    .defs
                    .range(prefix.clone()..)
                    .map(|p| p.0)
                    .take_while(|n| n.starts_with(&prefix))
                {
                    let m = last(d);
                    if parent(d) != a || matches!(m, "__init__" | "__new__" | "constructor") {
                        continue;
                    }
                    let kind = self.unit_kind(d);
                    let first = picked.entry((m, kind)).or_insert(d);
                    if **first != *d {
                        obs.entry(((*first).clone(), d.clone()))
                            .or_default()
                            .push(Witness::Inheritance(c.clone()));
                    }
                }
            }
        }
        self.base_obligations = Arc::new(obs);
        self.base_gaps = Arc::new(self.gaps.clone());
        self.timings.insert("roles", timer.elapsed().as_micros());
        self.compute_transfers(&roles);
        self.protocol_roles = Arc::new(roles);
        self.timings
            .insert("transfers", timer.elapsed().as_micros());
        self.assemble_obligations();
    }

    /// Attach one protocol member obligation for `class` and `role` with `witness`,
    /// matching accessor kinds via [`View::corresponding`] and honoring PEP 544 plain
    /// attributes / `@property` getters for `attr_only` and `"get"` protocol slots.
    ///
    /// If `class` has no matching member, the obligation names `class` itself as the
    /// implementation, which [`View::obligation`] reports as `unresolved_member`. Records
    /// nothing if a plain attribute satisfies the slot, if the member found is the protocol's
    /// own declaration, or if `witness` is `None`.
    ///
    /// Shared by [`View::assemble_obligations`] and [`View::refresh`] so incremental
    /// witness updates stay identical to cold builds.
    ///
    /// Args:
    /// - `obs`: Obligation table to update.
    /// - `class`: Concrete implementing class ID.
    /// - `role`: Protocol member requirement to bind.
    /// - `witness`: Evidence justifying this obligation (deduplicated on insertion).
    fn bind_role_member(
        &self,
        obs: &mut Obligations,
        class: &str,
        role: &protocols::RoleDecl,
        witness: Option<&Witness>,
    ) {
        let Some(w) = witness else {
            return;
        };
        let m = last(&role.decl_id);
        if role.attr_only {
            if let Some(id) = self
                .readable_member(class, m)
                .filter(|id| self.unit_kind(id) == Some("get"))
            {
                if id != role.decl_id {
                    let entry = obs.entry((id, role.decl_id.clone())).or_default();
                    if !entry.contains(w) {
                        entry.push(w.clone());
                    }
                }
                return;
            }
            if protocols::has_attribute(self, class, m) {
                return;
            }
            let entry = obs
                .entry((class.to_owned(), role.decl_id.clone()))
                .or_default();
            if !entry.contains(w) {
                entry.push(w.clone());
            }
            return;
        }
        let decl = &role.decl_id;
        let id = match self.corresponding(class, decl) {
            Some(id) => id,
            None if self.unit_kind(decl) == Some("get")
                && protocols::has_attribute(self, class, m) =>
            {
                return;
            }
            None => class.to_owned(),
        };
        if id != *decl {
            let entry = obs.entry((id, decl.clone())).or_default();
            if !entry.contains(w) {
                entry.push(w.clone());
            }
        }
    }

    /// Combine cached `base_obligations` and per-file transfer evidence with structural
    /// protocol analysis and caller verdicts, rebuilding `gaps`, `providers`, `obligations`,
    /// and protocol match tables.
    ///
    /// Safe to re-run during an incremental [`View::refresh`] whenever transfer pairs or
    /// `protocol_config` changed without touching base hierarchies.
    fn assemble_obligations(&mut self) {
        let mut obs = (*self.base_obligations).clone();
        let mut gaps = (*self.base_gaps).clone();
        let mut transfers = vec![];
        for (file, (pairs, gap)) in self.file_transfers.iter().enumerate() {
            gaps.extend(gap.clone());
            for (provider, role, site) in pairs {
                transfers.push((
                    provider.clone(),
                    role.clone(),
                    Witness::Transfer { file, site: *site },
                ));
            }
        }
        self.gaps = gaps;
        let mut providers: Map<String, Set<String>> = Map::new();
        for c in self.bases.keys() {
            for b in self.ancestors(c).iter() {
                providers.entry(b.clone()).or_default().insert(c.clone());
            }
        }
        let roles = self.protocol_roles.clone();
        let analysis = self.analyze_protocols(&roles, &mut providers, &transfers);
        self.analysis_gaps = Arc::new(analysis.gaps.clone());
        self.gaps.extend(analysis.gaps);
        for (t, r, witness) in transfers {
            let Some(members) = roles.get(&r) else {
                continue;
            };
            for k in providers.get(&t).into_iter().flatten() {
                if self.protocols.contains(k) {
                    continue;
                }
                for role in members.values() {
                    self.bind_role_member(&mut obs, k, role, Some(&witness));
                }
            }
        }
        // Add obligations from `ProtocolConfig::declared` and inline `codalu: implements` comments.
        for ((class, protocol), witnesses) in &analysis.explicit_witnesses {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for role in members.values() {
                for w in witnesses {
                    self.bind_role_member(&mut obs, class, role, Some(w));
                }
            }
        }
        // Add `potential` obligations for unjudged structural matches so protocol calls
        // classify as `covered` pending a one-shot oracle check. Only attach `Structural`
        // when no stronger witness already binds the pair.
        for (class, protocol) in &analysis.pending_matches {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for role in members.values() {
                if role.optional || role.attr_only {
                    continue;
                }
                let decl = &role.decl_id;
                let Some(id) = self.corresponding(class, decl) else {
                    continue;
                };
                if id != *decl {
                    let entry = obs.entry((id, decl.clone())).or_default();
                    if entry.is_empty() {
                        entry.push(Witness::Structural(class.clone()));
                    }
                }
            }
        }
        for witnesses in obs.values_mut() {
            let mut seen = Set::new();
            witnesses.retain(|w| seen.insert(w.clone()));
        }
        self.structural_matches = Arc::new(analysis.structural_matches);
        self.bound_pairs = Arc::new(analysis.bound_pairs);
        self.excluded_pairs = Arc::new(analysis.excluded_pairs);
        self.pending_protocol_matches = Arc::new(analysis.pending_matches);
        self.providers = Arc::new(providers);
        self.obligations = Arc::new(obs);
    }
}

impl View {
    /// Match built-in idioms against a dependency's normal import path.
    /// A checkout implementation such as a local copy.py can define its
    /// own behavior. Stubs may be supplied in the project or a search root.
    ///
    /// Args:
    /// - `id`: Fully resolved function or class name.
    ///
    /// Returns:
    /// The unprefixed name for an external or stubbed definition. None for
    /// definitions implemented in project source.
    fn library_name<'a>(&self, id: &'a str) -> Option<&'a str> {
        if self
            .defs
            .get(id)
            .is_some_and(|(path, _)| !path.starts_with("@deps/") && !path.ends_with(".pyi"))
        {
            return None;
        }
        Some(unscoped(id))
    }

    /// Recognize the base class behind the common PyTorch module re-exports.
    ///
    /// Args:
    /// - `class`: Resolved class ID in this view.
    ///
    /// Returns:
    /// True for a supported PyTorch Module spelling from a library or stub.
    fn torch_module(&self, class: &str) -> bool {
        matches!(
            self.library_name(class),
            Some("torch.nn.Module" | "torch.nn.modules.Module" | "torch.nn.modules.module.Module")
        )
    }

    /// Accept the shortest unambiguous spelling a client can supply.
    ///
    /// Args:
    /// - `name`: Exact ID or dotted suffix. Exact matches take precedence.
    ///
    /// Returns:
    /// The full ID, or a diagnostic for an unknown or ambiguous query.
    pub fn target(&self, name: &str) -> Result<String, String> {
        if self.defs.contains_key(name) {
            return Ok(name.into());
        }
        let suffix = format!(".{name}");
        let mut found = self
            .defs
            .keys()
            .filter(|n| n.ends_with(&suffix) || unscoped(n) == name);
        let id = found.next().ok_or_else(|| format!("unknown unit {name}"))?;
        if found.next().is_some() {
            return Err(format!("ambiguous unit {name}, include the module"));
        }
        Ok(id.clone())
    }
    /// Measure how many distinct contract questions this view poses.
    ///
    /// Returns:
    /// Number of implementation/declaration pairs, including conventions.
    pub fn obligation_count(&self) -> usize {
        self.obligations.len()
    }

    /// Recover evidence for a structural hand-over from this view's syntax.
    ///
    /// Args:
    /// - `file`: Index in the sorted path list.
    /// - `site`: Site index in that file. Both indices must be valid or indexing panics.
    ///
    /// Returns:
    /// The expression and its location. For a named call, include the callee
    /// when known. A change to its parameter can bind an unchanged argument.
    fn transfer_location(&self, file: usize, site: usize) -> Value {
        let path = &self.paths[file];
        let f = &self.files[path];
        let s = &f.facts.sites[site];
        let mut location = self.location(path, s);
        location["expression"] = json!(s.expr);
        if s.kind == SiteKind::Call {
            let callee = self.direct(path, f, s);
            if self.defs.contains_key(&callee) {
                location["callee"] = json!(callee);
            }
        }
        location
    }

    /// Format one `(implementation, declaration)` obligation and its witnesses as JSON.
    ///
    /// Reporting `"documented": true` only indicates that `d` has a non-empty docstring;
    /// it says nothing about whether `i` actually honors that contract. Panics if `i` or
    /// any class referenced by `Inheritance`/`Structural` witnesses is absent from `defs`.
    ///
    /// Args:
    /// - `i`: Indexed implementation ID (or class ID when the required member is missing).
    /// - `d`: Declaration or language-convention ID.
    /// - `witnesses`: Non-empty witness list for `(i, d)` in this view.
    ///
    /// Returns:
    /// JSON object with `implementation`, `declaration`, `check`, `documented`, `witnesses`,
    /// and (when `i` is a class missing the member on a non-`potential` obligation)
    /// `unresolved_member`. A nested class that overrides an inherited one misses nothing.
    fn obligation(&self, i: &str, d: &str, witnesses: &[Witness]) -> Value {
        let w=witnesses.iter().map(|w|match w {
            Witness::Inheritance(c)=>{
                let (path,_) = &self.defs[c];
                let u=self.unit(c).unwrap();
                json!({"kind":"inheritance","class":c,"path":path,"content_hash":self.files[path].hash,"start":u.start,"end":u.end})
            }
            Witness::Convention=>json!({"kind":"convention","path":self.defs[i].0}),
            Witness::External=>json!({"kind":"external_trait","path":self.defs[i].0}),
            Witness::Declared=>json!({"kind":"declared","path":self.defs[i].0}),
            Witness::Comment{path,start,end}=>json!({"kind":"comment","path":path,"content_hash":self.files[path].hash,"start":start,"end":end}),
            Witness::Transfer{file,site}=>json!({"kind":SiteKind::HandOver,"location":self.transfer_location(*file,*site)}),
            Witness::Structural(c)=>{
                let (path,_) = &self.defs[c];
                let u=self.unit(c).unwrap();
                json!({"kind":"structural","class":c,"path":path,"content_hash":self.files[path].hash,"start":u.start,"end":u.end})
            }
        }).collect::<Vec<_>>();
        let kind = check_kind(witnesses);
        let mut result = json!({"implementation":i,"declaration":d,"check":kind,
               "documented":self.unit(d).is_some_and(|u|!u.doc.is_empty()),"witnesses":w});
        // Inheritance relates a member to a member, so there a class is the member itself.
        let is_member = witnesses
            .iter()
            .any(|w| matches!(w, Witness::Inheritance(_)));
        if self.bases.contains_key(i) && !is_member && kind != "potential" {
            result["unresolved_member"] = json!(last(d));
        }
        result
    }
    /// List the contracts to inspect when either endpoint changes.
    ///
    /// Args:
    /// - `target`: Optional exact ID on either side. Omit it to inspect every pair.
    ///
    /// Returns:
    /// One entry per matching pair with all its witnesses, in pair order.
    pub fn bindings(&self, target: Option<&str>) -> Vec<Value> {
        self.obligations
            .iter()
            .filter(|((i, d), _)| target.is_none_or(|t| t == i || t == d))
            .map(|((i, d), w)| self.obligation(i, d, w))
            .collect()
    }
    /// Follow member names through a redirected module or class. Re-exporting
    /// a different `Writer` can change `writer.save()` in an unchanged caller.
    ///
    /// Args:
    /// - `id`: ID of the exported definition.
    ///
    /// Returns:
    /// Immediate member names, sorted, each with its expanded destination. The first owner in
    /// lookup order supplies a name that several declare. Empty for other unit kinds.
    fn visible_members(&self, id: &str) -> Map<String, String> {
        let mut members = Map::new();
        if !matches!(self.unit(id).map(|u| u.kind), Some("module" | "class")) {
            return members;
        }
        for owner in self.ancestors(id).iter() {
            let prefix = format!("{owner}.");
            for name in self
                .defs
                .range(prefix.clone()..)
                .map(|p| p.0)
                .take_while(|n| n.starts_with(&prefix))
                .chain(
                    self.aliases
                        .range(prefix.clone()..)
                        .map(|p| p.0)
                        .take_while(|n| n.starts_with(&prefix)),
                )
            {
                let suffix = &name[prefix.len()..];
                if !suffix.contains('.') {
                    members
                        .entry(suffix.to_owned())
                        .or_insert_with(|| self.expand(name));
                }
            }
        }
        members
    }

    /// Diff this snapshot against `old` to identify changed units, redirected bindings,
    /// changed contract obligations, and structural protocol transitions.
    ///
    /// Detects affected targets even when neither endpoint's body was edited (for example,
    /// when a re-export, base class list, callback table, or Python export changed).
    /// Moving a transfer witness without changing the obligation's `check` kind does not
    /// churn obligations, whereas changing `check` (e.g. `"conformance"` to `"compatibility"`)
    /// reports the old form in `removed_obligations` and the new form in `added_obligations`.
    ///
    /// Args:
    /// - `old`: Earlier view of the same checkout (`self` is the newer snapshot).
    ///
    /// Returns:
    /// JSON object with `units`, `bindings`, sorted `candidates` (filtered to IDs present
    /// in at least one view), `added_obligations`, `removed_obligations`,
    /// `protocol_matches`, and `protocol_unmatches`. Missing units serialize as JSON `null`.
    /// Inspect both views' `gaps` separately for coverage caveats.
    pub fn changes(&self, old: &Self) -> Value {
        let mut units = vec![];
        let mut bindings = vec![];
        let mut targets = Set::new();
        let shared = Arc::ptr_eq(&self.defs, &old.defs);
        let ids: Set<_> = if shared {
            self.files
                .values()
                .zip(old.files.values())
                .filter(|(f, prev)| !Arc::ptr_eq(f, prev) && f.hash != prev.hash)
                .flat_map(|(f, _)| f.facts.units.iter().map(|u| join(&f.module, &u.name)))
                .collect()
        } else {
            self.defs.keys().chain(old.defs.keys()).cloned().collect()
        };
        for id in &ids {
            if self.unit(id).map(|u| &u.hash) != old.unit(id).map(|u| &u.hash) {
                units.push(json!({"id":id,"old":old.describe(id),"new":self.describe(id)}));
                targets.insert(id.clone());
            }
        }
        if !shared {
            self.indirect
                .changes(&old.indirect, &mut bindings, &mut targets);
            let mut swapped = vec![];
            for n in self
                .aliases
                .keys()
                .chain(old.aliases.keys())
                .collect::<Set<_>>()
            {
                let a = old.expand(n);
                let b = self.expand(n);
                if a != b {
                    targets.extend([a.clone(), b.clone()]);
                    bindings.push(json!({"name":n,"old":a,"new":b}));
                    if old.aliases.contains_key(n) && self.aliases.contains_key(n) {
                        swapped.push((n.clone(), a, b));
                    }
                }
            }
            for (name, a, b) in self.reopened_names(old) {
                bindings.push(json!({"name":name,"old":a.first(),"new":b.first()}));
                targets.extend(a.into_iter().chain(b));
            }
            // Follow nested exports once per pair. Two packages may re-export
            // each other or offer several public spellings for the same class.
            let mut visited = Set::new();
            while let Some((name, a, b)) = swapped.pop() {
                if !visited.insert((a.clone(), b.clone())) {
                    continue;
                }
                let before = old.visible_members(&a);
                let after = self.visible_members(&b);
                for key in before.keys().chain(after.keys()).collect::<Set<_>>() {
                    let (left, right) = (before.get(key), after.get(key));
                    if left == right {
                        continue;
                    }
                    let child = join(&name, key);
                    targets.extend(left.into_iter().chain(right).cloned());
                    bindings.push(json!({"name":child,"old":left,"new":right}));
                    if let (Some(left), Some(right)) = (left, right) {
                        swapped.push((child, left.clone(), right.clone()));
                    }
                }
            }
            for c in self
                .bases
                .keys()
                .chain(old.bases.keys())
                .collect::<Set<_>>()
            {
                if old.ancestors(c) == self.ancestors(c) {
                    continue;
                }
                let mut members = Set::new();
                for view in [old, self] {
                    for base in view.ancestors(c).iter() {
                        let prefix = format!("{base}.");
                        for n in view
                            .defs
                            .range(prefix.clone()..)
                            .map(|p| p.0)
                            .take_while(|n| n.starts_with(&prefix))
                        {
                            members.insert(last(n));
                        }
                    }
                }
                for m in members {
                    let a = old.member(c, m);
                    let b = self.member(c, m);
                    if a != b {
                        targets.extend(a.iter().chain(&b).cloned());
                        bindings.push(json!({"name":join(c,m),"old":a,"new":b}));
                    }
                }
            }
        }
        targets.retain(|id| old.defs.contains_key(id) || self.defs.contains_key(id));
        // Moving a witness preserves the question. Dropping an explicit
        // promise while a structural use remains changes the question.
        let difference = |view: &View, other: &View| {
            view.obligations
                .iter()
                .filter(|(pair, witnesses)| {
                    other
                        .obligations
                        .get(*pair)
                        .is_none_or(|before| check_kind(before) != check_kind(witnesses))
                })
                .map(|((i, d), w)| view.obligation(i, d, w))
                .collect::<Vec<_>>()
        };
        let (protocol_matches, protocol_unmatches) = self.protocol_diffs(old);
        json!({"units":units,"bindings":bindings,"candidates":targets,
               "added_obligations":difference(self,old),"removed_obligations":difference(old,self),
               "protocol_matches":protocol_matches,"protocol_unmatches":protocol_unmatches})
    }
    /// Resolve a site's spelling directly without inferring a value receiver.
    ///
    /// Imports, aliases, and textual names start at the file's linked module (outside local
    /// variable scopes); non-path calls use [`View::callee`] to unwrap Python generic class
    /// specializations; everything else uses [`View::resolve_name`] with `qualified_path`
    /// set for [`Access::Path`].
    ///
    /// Args:
    /// - `path`: Indexed path of the file containing `s`.
    /// - `f`: File at `path`.
    /// - `s`: Site originating in `f`.
    ///
    /// Returns:
    /// Expanded definition ID or an unresolved spelling.
    fn direct(&self, path: &str, f: &File, s: &Site) -> String {
        let scope = f.facts.scope_name(s.scope);
        if matches!(
            s.kind,
            SiteKind::Alias | SiteKind::Import | SiteKind::NameInText | SiteKind::Text
        ) {
            self.expand(&relative_in(f, path, scope, &s.expr))
        } else if s.kind == SiteKind::Call && s.access != Access::Path {
            self.callee(f, scope, &s.expr)
        } else {
            self.resolve_name(f, scope, &s.expr, s.access == Access::Path)
        }
    }
}

impl View {
    /// List the definitions that `target` directly calls, reads, decorates, or invokes
    /// implicitly (such as dataclass `__post_init__` hooks or literal callback tables).
    ///
    /// Explicit [`Access::Path`] sites never dispatch on a same-named local variable.
    /// Write, delete, and plain reference sites are omitted, and dynamic/indirect dispatch
    /// that cannot be statically resolved leaves `definitions` empty.
    ///
    /// C, C++ and CUDA files differ: every call is listed, and a site of any other kind if its
    /// name stands for one known unit.
    ///
    /// Args:
    /// - `target`: Exact qualified ID of the enclosing review unit.
    ///
    /// Returns:
    /// One JSON row (`site`, `expression`, `definitions`) per listed site owned by `target`:
    /// `Call`, `Read`, `Decorate` and `Implicit` sites, except in the C family as said above.
    /// An empty list if `target` is not in `defs`.
    pub fn callees(&self, target: &str) -> Vec<Value> {
        let Some((p, i)) = self.defs.get(target) else {
            return vec![];
        };
        let f = &self.files[p];
        let mut results = vec![];
        for (index, s) in f.facts.sites.iter().enumerate() {
            if s.owner != *i {
                continue;
            }
            if f.language.is_c_family() {
                let ids = self.callees_by_name(f, s);
                if s.kind == SiteKind::Call || !ids.is_empty() {
                    results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
                }
                continue;
            }
            if !matches!(
                s.kind,
                SiteKind::Call | SiteKind::Read | SiteKind::Decorate | SiteKind::Implicit
            ) {
                continue;
            }
            if f.facts.scoping.is_some() {
                let ids = self.scoped_callees(f, s);
                results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
                continue;
            }
            let mut ids = Set::new();
            let d = self.direct(p, f, s);
            if s.kind == SiteKind::Call {
                if let Some(hook) = self.indirect.hooks.get(&d) {
                    ids.insert(hook.target.clone());
                }
                if let Ok(slot) = f
                    .facts
                    .indexed_calls
                    .binary_search_by_key(&index, |(j, _)| *j)
                {
                    let raw = &f.facts.indexed_calls[slot].1;
                    let table = self.resolve(f, f.facts.scope_name(s.scope), raw);
                    if let Some(callbacks) = self.indirect.tables.get(&table) {
                        ids.extend(callbacks.iter().cloned());
                    }
                }
            }
            if self.defs.contains_key(&d) {
                ids.insert(d);
            }
            if s.access != Access::Path
                && let Some((x, m)) = s.expr.rsplit_once('.')
            {
                for raw_t in self.types(f, f.facts.scope_name(s.scope), x) {
                    let targets: Vec<&str> =
                        types::unwrap_type_of(self, &raw_t).unwrap_or_else(|| vec![raw_t.as_str()]);
                    for t in targets {
                        let resolved = if s.kind == SiteKind::Read {
                            self.readable_member(t, m)
                        } else {
                            self.member(t, m)
                        };
                        if let Some(id) = resolved {
                            ids.insert(id);
                        }
                    }
                }
            }
            results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
        }
        results
    }
    /// Collect annotation diagnostics across all files in review scope.
    ///
    /// Reports adapter lint diagnostics (`Boundary` as `"error"`, `DynamicLookup` as
    /// `"warning"`), explicit type claims (`"type_claim"` as `"warning"`), and dotted
    /// method calls to project member names whose receiver type cannot be resolved to a
    /// known class, null, or Python built-in (`"receiver"` as `"suggestion"`, including
    /// upstream `origins` such as an unannotated factory in another file).
    ///
    /// Returns:
    /// JSON diagnostic objects in file order. Within a file the adapter's diagnostics come first,
    /// then the type claims it recorded, by name, then the diagnostics about sites in site order.
    /// Origin locations may point into declaration-only files outside review scope.
    pub fn lint(&self) -> Vec<Value> {
        let mut result = vec![];
        let names: Set<_> = self
            .defs
            .iter()
            .filter(|(_, (path, _))| !path.starts_with("@deps/"))
            .map(|(name, _)| last(name))
            .collect();
        for (path, f) in &self.files {
            if !f.review {
                continue;
            }
            for (offset, kind, msg) in &f.facts.lint {
                let severity = if *kind == LintKind::Boundary {
                    "error"
                } else {
                    "warning"
                };
                result.push(json!({"path":path,"content_hash":f.hash,"start":offset,
                    "kind":kind,"severity":severity,"message":msg}));
            }
            for (key, offset) in &f.facts.claims {
                result.push(json!({"path":path,"content_hash":f.hash,"start":offset,
                    "kind":"type_claim","severity":"warning","message":format!("check declared type of {key}")}));
            }
            for s in &f.facts.sites {
                if f.language.is_python()
                    && s.kind == SiteKind::Call
                    && matches!(
                        self.library_name(&self.direct(path, f, s)),
                        Some("typing.cast" | "typing_extensions.cast" | "cast")
                    )
                    && !f
                        .facts
                        .claims
                        .values()
                        .any(|&pos| pos >= s.start && pos <= s.end)
                {
                    let owner = &f.facts.units[s.owner].name;
                    let label = if let Some(ty) = s.args.first() {
                        format!("{}({ty})", join(owner, "cast"))
                    } else {
                        join(owner, "cast")
                    };
                    result.push(json!({"path":path,"content_hash":f.hash,"start":s.start,
                        "kind":"type_claim","severity":"warning","message":format!("check declared type of {label}")}));
                }
                if s.kind != SiteKind::Call || s.access == Access::Path {
                    continue;
                }
                let Some((x, m)) = s.expr.rsplit_once('.') else {
                    continue;
                };
                if !names.contains(m) || self.defs.contains_key(&self.direct(path, f, s)) {
                    continue;
                }
                let evidence = self.evidence(f, f.facts.scope_name(s.scope), x);
                if !evidence.types.iter().any(|raw_k| {
                    let unwrapped = types::unwrap_type_of(self, raw_k);
                    let raw_slice = [raw_k.as_str()];
                    let targets = unwrapped.as_deref().unwrap_or(&raw_slice);
                    targets.iter().any(|&k| {
                        !self.bases.contains_key(k)
                            && !matches!(k, "None" | "NoneType" | "null" | "undefined")
                            // A library type is known there, and nothing the project can change.
                            && (f.facts.scoping.is_none() || types::scoping::is_unknown(k))
                            && !(f.language.is_python() && python_builtin(k))
                    })
                }) {
                    continue;
                }
                let mut message = format!("unknown receiver {x} for {m}");
                if let Some(origin) = evidence.origins.first() {
                    message.push_str(&format!(
                        " ({}, {})",
                        origin["name"].as_str().unwrap_or_default(),
                        origin["cause"].as_str().unwrap_or_default()
                    ));
                }
                result.push(json!({"site":self.location(path,s),"kind":"receiver",
                    "severity":"suggestion","origins":evidence.origins,"message":message}));
            }
        }
        result
    }
}
/// Put a class and everything it derives from in an order in which each class comes before its
/// base classes.
///
/// Java, Kotlin and C# let two classes name the same interfaces in different orders, for which
/// there is no C3 order.
///
/// Args:
/// - `class`: Qualified class ID.
/// - `bases`: Direct base classes in declaration order.
/// - `parts`: Class with several parts to all of them. They stand side by side.
///
/// Returns:
/// The order, in which the first of two unrelated base classes comes first. `None` if a class
/// derives from itself.
fn subclasses_first(
    class: &str,
    bases: &Map<String, Vec<String>>,
    parts: &Map<String, Vec<String>>,
) -> Option<Vec<String>> {
    // Each entry is a class and whether its base classes are done.
    let mut todo = vec![(class, false)];
    let mut open: Vec<&str> = vec![];
    let mut done: Vec<String> = vec![];
    while let Some((name, is_done)) = todo.pop() {
        if is_done {
            open.pop();
            done.push(name.to_owned());
        } else if open.contains(&name) {
            return None;
        } else if !done.iter().any(|other| other == name) {
            open.push(name);
            todo.push((name, true));
            let parents = bases.get(name).into_iter().flatten();
            todo.extend(parents.map(|base| (base.as_str(), false)));
        }
    }
    done.reverse();
    Some(
        done.iter()
            .flat_map(|name| all_parts(name, parts))
            .collect(),
    )
}
/// List a class with its other parts.
///
/// Args:
/// - `class`: Qualified class ID.
/// - `parts`: Class with several parts to all of them.
///
/// Returns:
/// The class first, then the others.
fn all_parts(class: &str, parts: &Map<String, Vec<String>>) -> Vec<String> {
    let others = parts.get(class).into_iter().flatten();
    let others = others.filter(|other| *other != class).cloned();
    std::iter::once(class.to_owned()).chain(others).collect()
}
/// Compute the C3 linearization (method resolution order) of `class`, preserving
/// local base precedence and treating unindexed external classes as leaf nodes.
///
/// Successful results are cached in `memo` for reuse across subclasses.
///
/// Args:
/// - `class`: Qualified class or trait ID whose lookup order is requested.
/// - `bases`: Direct base classes/traits in declaration order.
/// - `parts`: Class with several parts to all of them. They stand side by side.
/// - `memo`: Shared memoization cache populated on successful merges.
/// - `depth`: Current recursion depth, starting at 0.
///
/// Returns:
/// Class-first MRO list, or `None` on C3 order conflicts, cycles, or depth exceeding 128.
fn linearize(
    class: &str,
    bases: &Map<String, Vec<String>>,
    parts: &Map<String, Vec<String>>,
    memo: &mut Map<String, Vec<String>>,
    depth: usize,
) -> Option<Vec<String>> {
    if let Some(order) = memo.get(class) {
        return Some(order.clone());
    }
    if depth > 128 {
        return None;
    }
    let Some(parents) = bases.get(class) else {
        return Some(vec![class.into()]);
    };
    let mut sequences = vec![];
    for p in parents {
        sequences.push(linearize(p, bases, parts, memo, depth + 1)?);
    }
    sequences.push(parents.clone());
    let mut order = all_parts(class, parts);
    loop {
        sequences.retain(|s| !s.is_empty());
        if sequences.is_empty() {
            break;
        }
        let next = sequences
            .iter()
            .map(|s| &s[0])
            .find(|n| !sequences.iter().any(|s| s[1..].contains(n)))?
            .clone();
        for s in &mut sequences {
            if s[0] == next {
                s.remove(0);
            }
        }
        order.push(next);
    }
    memo.insert(class.into(), order.clone());
    Some(order)
}
