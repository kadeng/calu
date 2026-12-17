//! Load Python dependency declarations on demand from configured `search_roots`.
//!
//! External stubs and library sources supply base classes, parameter/return
//! types, and re-exports for packages outside the checkout. Loaded files are
//! stored under synthetic `@deps/` paths with `review = false`, so their
//! declarations participate in name and type resolution without producing
//! review sites. Source files are parsed statically and never imported or
//! executed.
//!
//! Loading is symbol-driven and capped at 2,048 dependency files per call:
//! starting from imports and qualified references in checkout files, only the
//! modules and transitive re-exports, aliases, bases, parameter types, or
//! return types reachable from referenced symbols are read from `search_roots`,
//! avoiding full virtualenv crawls. Standard library modules (and
//! `typing_extensions`) are still loaded if stubs exist in `search_roots`, but
//! their absence does not trigger missing-dependency coverage gaps.

use super::{Arc, File, Files, Map, Path, PathBuf, Pool, Result, V, json, parse};
use codalu_core::{SiteKind, resolve::relative};
use std::collections::{BTreeMap, BTreeSet};

/// Recognize Python standard library top-level modules plus `typing_extensions`.
///
/// Used only when emitting missing-dependency coverage gaps at the end of
/// [`python`]: when `search_roots` points at a virtualenv's `site-packages`,
/// third-party packages live there while stdlib modules do not, so exempting
/// stdlib avoids flooding every report with spurious gaps. If stubs for these
/// modules do exist in `search_roots` (for example, a typeshed tree), they are
/// still loaded on demand.
///
/// Args:
/// - `top`: Leading module component before any `.`.
///
/// Returns:
/// `true` when `top` is in the static Python stdlib list or is `"typing_extensions"`.
fn is_python_stdlib(top: &str) -> bool {
    matches!(
        top,
        "__future__"
            | "_thread"
            | "abc"
            | "annotationlib"
            | "antigravity"
            | "argparse"
            | "array"
            | "ast"
            | "asyncio"
            | "atexit"
            | "base64"
            | "bdb"
            | "binascii"
            | "bisect"
            | "builtins"
            | "bz2"
            | "cProfile"
            | "calendar"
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
            | "csv"
            | "ctypes"
            | "curses"
            | "dataclasses"
            | "datetime"
            | "dbm"
            | "decimal"
            | "difflib"
            | "dis"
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
            | "importlib"
            | "inspect"
            | "io"
            | "ipaddress"
            | "itertools"
            | "json"
            | "keyword"
            | "linecache"
            | "locale"
            | "logging"
            | "lzma"
            | "mailbox"
            | "marshal"
            | "math"
            | "mimetypes"
            | "mmap"
            | "modulefinder"
            | "msvcrt"
            | "multiprocessing"
            | "netrc"
            | "nt"
            | "ntpath"
            | "nturl2path"
            | "numbers"
            | "opcode"
            | "operator"
            | "optparse"
            | "os"
            | "pathlib"
            | "pdb"
            | "pickle"
            | "pickletools"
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
            | "smtplib"
            | "socket"
            | "socketserver"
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
            | "symtable"
            | "sys"
            | "sysconfig"
            | "syslog"
            | "tabnanny"
            | "tarfile"
            | "tempfile"
            | "termios"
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
            | "uuid"
            | "venv"
            | "warnings"
            | "wave"
            | "weakref"
            | "webbrowser"
            | "winreg"
            | "winsound"
            | "wsgiref"
            | "xml"
            | "xmlrpc"
            | "zipapp"
            | "zipfile"
            | "zipimport"
            | "zlib"
            | "zoneinfo"
    )
}

/// Verify that a dotted module spelling is safe to convert into a relative
/// filesystem path (dots -> `/`) without path traversal or empty segments.
///
/// Args:
/// - `name`: Candidate dotted module name.
///
/// Returns:
/// `true` when `name` is non-empty and every `.`-separated segment consists
/// solely of alphanumeric or `_` characters.
fn valid_module(name: &str) -> bool {
    !name.is_empty()
        && name
            .split('.')
            .all(|n| !n.is_empty() && n.chars().all(|c| c.is_alphanumeric() || c == '_'))
}

/// Extract candidate bare or dotted identifier references from a type
/// annotation or base-class expression so on-demand loading can follow them.
///
/// Args:
/// - `expr`: Raw type annotation or base-class spelling.
///
/// Returns:
/// Iterator over non-empty slices of alphanumeric, `_`, and `.` characters
/// (with leading/trailing dots trimmed) that do not begin with an ASCII digit.
fn dotted_refs(expr: &str) -> impl Iterator<Item = &str> {
    expr.split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '.'))
        .map(|s| s.trim_matches('.'))
        .filter(|s| !s.is_empty() && !s.chars().next().unwrap().is_ascii_digit())
}

/// Yield raw import and alias site spellings from a file in site order.
///
/// Used both for Python dependency discovery and by `Layout::restore_links`
/// to check whether a file's import spellings changed across edits.
///
/// Args:
/// - `file`: Parsed file (before or after linking).
///
/// Returns:
/// Iterator over `expr` strings of `SiteKind::Import` and `SiteKind::Alias` sites.
pub(super) fn import_sites(file: &File) -> impl Iterator<Item = &str> {
    file.facts
        .sites
        .iter()
        .filter(|s| matches!(s.kind, SiteKind::Import | SiteKind::Alias))
        .map(|s| s.expr.as_str())
}

/// Resolve each raw import spelling in `file` relative to its module and path.
///
/// Args:
/// - `path`: Checkout or `@deps/` path of the importing file.
/// - `file`: File with its assigned `module` and `links`.
///
/// Returns:
/// Iterator of resolved dotted import targets (may contain duplicates and
/// `module.symbol` paths as well as pure module names).
fn imports<'a>(path: &'a str, file: &'a File) -> impl Iterator<Item = String> + 'a {
    import_sites(file).map(|name| relative(file, path, name))
}

/// Locate, read, and parse the highest-priority Python declaration file for one
/// module across `roots`.
///
/// Within each root, searches in order `.pyi`, `/__init__.pyi`, `.py`,
/// `/__init__.py` so type stubs win over implementation files in the same root.
/// Symlinks are followed only when their canonicalized target remains inside
/// that search root `dir`; targets escaping `dir` are skipped.
///
/// Args:
/// - `roots`: Canonicalized `search_roots` directories, in priority order.
/// - `name`: Validated dotted module name.
/// - `pool`: Cross-view syntax cache for avoiding redundant parses.
///
/// Returns:
/// `Ok(Some(("@deps/...", File)))` with `review = false` and `file.module = name`,
/// `Ok(None)` if no matching file exists inside `roots`, or `Err` on I/O failure.
/// Syntax or decode errors are recorded as gaps inside the returned `File`.
fn python_source(
    roots: &[PathBuf],
    name: &str,
    pool: &Pool,
) -> std::io::Result<Option<(String, Arc<File>)>> {
    let leaf = name.replace('.', "/");
    for dir in roots {
        for suffix in [".pyi", "/__init__.pyi", ".py", "/__init__.py"] {
            let full = dir.join(format!("{leaf}{suffix}"));
            if !full.is_file() {
                continue;
            }
            let canonical = full.canonicalize()?;
            // Allow symlinks inside the search root (e.g. virtualenv layouts)
            // while refusing links that escape outside `dir`.
            if !canonical.starts_with(dir) {
                continue;
            }
            let data = std::fs::read(canonical)?;
            let path = format!("@deps/{leaf}{suffix}");
            let mut file = parse(&path, &data, None, false, pool);
            Arc::make_mut(&mut file).module = name.to_owned();
            return Ok(Some((path, file)));
        }
    }
    Ok(None)
}

/// Enqueue a resolved dotted import target for on-demand dependency loading.
///
/// Because Python syntax (`from pkg import x`) cannot distinguish a submodule
/// `pkg.x` from a symbol `x` defined in `pkg` before reading disk, a non-star
/// target `a.b.c` queues:
/// - `a.b.c` itself as a candidate module,
/// - `(a.b, c)` in `pending_symbols` (along with `a.b` as a module) in case `c`
///   is a symbol or re-export inside `a.b`, and
/// - every ancestor package prefix (`a.b`, `a`) so package roots are loaded.
///
/// Wildcard targets (`mod.*`) queue `mod` and `(mod, "*")` without queueing
/// ancestor packages. Modules already in `project_modules` are never queued.
///
/// Args:
/// - `raw`: Fully resolved dotted import target (optionally ending in `.*`).
/// - `project_modules`: Module names already supplied by the checkout.
/// - `wanted_modules`: Worklist of external dependency modules to locate and read.
/// - `pending_symbols`: Map from dependency module name to symbols to inspect once loaded.
fn request_target(
    raw: &str,
    project_modules: &BTreeSet<String>,
    wanted_modules: &mut BTreeSet<String>,
    pending_symbols: &mut BTreeMap<String, BTreeSet<String>>,
) {
    if let Some(mod_name) = raw.strip_suffix(".*") {
        if valid_module(mod_name) && !project_modules.contains(mod_name) {
            wanted_modules.insert(mod_name.to_owned());
            pending_symbols
                .entry(mod_name.to_owned())
                .or_default()
                .insert("*".to_owned());
        }
        return;
    }
    if !valid_module(raw) {
        return;
    }
    if !project_modules.contains(raw) {
        wanted_modules.insert(raw.to_owned());
    }
    if let Some((parent_mod, sym)) = raw.rsplit_once('.')
        && !project_modules.contains(parent_mod)
    {
        wanted_modules.insert(parent_mod.to_owned());
        pending_symbols
            .entry(parent_mod.to_owned())
            .or_default()
            .insert(sym.to_owned());
    }
    // Queue ancestor packages so `pkg.sub` also loads `pkg/__init__.py{,i}`.
    let mut prefix = raw;
    while let Some((head, _)) = prefix.rsplit_once('.') {
        if !project_modules.contains(head) {
            wanted_modules.insert(head.to_owned());
        }
        prefix = head;
    }
}

/// Expand one requested symbol inside an already-loaded `@deps/` file,
/// enqueueing only the transitive targets needed to understand that symbol.
///
/// - For `sym == "*"`: queues every top-level named import in `file.facts.imports`.
/// - Otherwise checks `file.facts.imports`, `value_aliases`, `type_aliases`,
///   and matching `units` (following their `bases`, parameter type annotations,
///   and `returns`, plus `{sym}.__init__` and `{sym}.__new__` parameter types
///   when `sym` is a class).
/// - If `sym` is not declared or imported locally in `file`, forwards `sym` to
///   any `from ... import *` wildcard re-exports in `file`.
///
/// Args:
/// - `path`: Synthetic `@deps/` path of the loaded dependency file.
/// - `file`: Loaded dependency file whose facts to inspect.
/// - `sym`: Requested symbol name, or `"*"` for a wildcard import.
/// - `project_modules`: Module names already supplied by the checkout.
/// - `wanted_modules`: Worklist of dependency modules to load.
/// - `pending_symbols`: Worklist of `(module, symbol)` pairs to expand.
fn follow_symbol(
    path: &str,
    file: &File,
    sym: &str,
    project_modules: &BTreeSet<String>,
    wanted_modules: &mut BTreeSet<String>,
    pending_symbols: &mut BTreeMap<String, BTreeSet<String>>,
) {
    let f = &file.facts;
    if sym == "*" {
        for (name, dest) in &f.imports {
            if !name.contains('.') {
                let target = relative(file, path, dest);
                request_target(&target, project_modules, wanted_modules, pending_symbols);
            }
        }
        return;
    }
    let mut found_local = false;
    if let Some(dest) = f.imports.get(sym) {
        found_local = true;
        let target = relative(file, path, dest);
        request_target(&target, project_modules, wanted_modules, pending_symbols);
    }
    if let Some(aliases) = f.value_aliases.get(sym) {
        found_local = true;
        for raw in aliases {
            follow_ref(
                path,
                file,
                raw,
                project_modules,
                wanted_modules,
                pending_symbols,
            );
        }
    }
    if let Some(rhs) = f.type_aliases.get(sym) {
        found_local = true;
        for item in dotted_refs(rhs) {
            follow_ref(
                path,
                file,
                item,
                project_modules,
                wanted_modules,
                pending_symbols,
            );
        }
    }
    let mut found_class = false;
    for u in &f.units {
        if u.name == sym {
            found_local = true;
            if u.kind == "class" {
                found_class = true;
            }
            for base in &u.bases {
                for item in dotted_refs(base) {
                    follow_ref(
                        path,
                        file,
                        item,
                        project_modules,
                        wanted_modules,
                        pending_symbols,
                    );
                }
            }
            for (_, ty) in &u.params {
                for item in dotted_refs(ty) {
                    follow_ref(
                        path,
                        file,
                        item,
                        project_modules,
                        wanted_modules,
                        pending_symbols,
                    );
                }
            }
            if !u.returns.is_empty() {
                for item in dotted_refs(&u.returns) {
                    follow_ref(
                        path,
                        file,
                        item,
                        project_modules,
                        wanted_modules,
                        pending_symbols,
                    );
                }
            }
        }
    }
    if found_class {
        let init = format!("{sym}.__init__");
        let new = format!("{sym}.__new__");
        for u in &f.units {
            if u.name == init || u.name == new {
                for (_, ty) in &u.params {
                    for item in dotted_refs(ty) {
                        follow_ref(
                            path,
                            file,
                            item,
                            project_modules,
                            wanted_modules,
                            pending_symbols,
                        );
                    }
                }
            }
        }
    }
    // If the symbol isn't directly declared or imported here, follow any `from .sub import *`.
    if !found_local {
        for raw in import_sites(file) {
            if let Some(star) = relative(file, path, raw).strip_suffix(".*")
                && valid_module(star)
                && !project_modules.contains(star)
            {
                wanted_modules.insert(star.to_owned());
                pending_symbols
                    .entry(star.to_owned())
                    .or_default()
                    .insert(sym.to_owned());
            }
        }
    }
}

/// Resolve a bare or dotted identifier referenced inside a `@deps/` file (such
/// as a base class, parameter/return type, or alias RHS) and enqueue its target.
///
/// If the leading segment is imported in `file.facts.imports`, resolves it and
/// queues the full target via [`request_target`]; if it is a bare local name
/// defined in the same module, queues `(file.module, head)` in `pending_symbols`.
///
/// Args:
/// - `path`: Synthetic `@deps/` path of the file containing `reference`.
/// - `file`: Loaded dependency file.
/// - `reference`: Bare or dotted identifier spelling.
/// - `project_modules`: Module names already supplied by the checkout.
/// - `wanted_modules`: Worklist of dependency modules to load.
/// - `pending_symbols`: Worklist of `(module, symbol)` pairs to expand.
fn follow_ref(
    path: &str,
    file: &File,
    reference: &str,
    project_modules: &BTreeSet<String>,
    wanted_modules: &mut BTreeSet<String>,
    pending_symbols: &mut BTreeMap<String, BTreeSet<String>>,
) {
    let (head, tail) = reference.split_once('.').unwrap_or((reference, ""));
    if let Some(dest) = file.facts.imports.get(head) {
        let base = relative(file, path, dest);
        let full = if tail.is_empty() {
            base
        } else {
            format!("{base}.{tail}")
        };
        request_target(&full, project_modules, wanted_modules, pending_symbols);
    } else if tail.is_empty() {
        pending_symbols
            .entry(file.module.clone())
            .or_default()
            .insert(head.to_owned());
    }
}

/// Seed symbol and submodule requests from qualified references in a checkout
/// file (such as `dep.sub.Base` after `import dep`).
///
/// Because `import dep` alone does not name `dep.sub` or `Base`, scanning
/// non-import/non-text sites plus unit `bases`, `params`, `returns`, and
/// `decorators` lets on-demand loading fetch only the referenced submodules and
/// symbols without crawling the entire `dep` package.
///
/// Args:
/// - `path`: Checkout path of the project file.
/// - `file`: Parsed project file.
/// - `project_modules`: Module names already supplied by the checkout.
/// - `wanted_modules`: Worklist of dependency modules to load.
/// - `pending_symbols`: Worklist of `(module, symbol)` pairs to expand.
fn seed_project_refs(
    path: &str,
    file: &File,
    project_modules: &BTreeSet<String>,
    wanted_modules: &mut BTreeSet<String>,
    pending_symbols: &mut BTreeMap<String, BTreeSet<String>>,
) {
    let f = &file.facts;
    if f.imports.is_empty() {
        return;
    }
    let mut handle = |expr: &str| {
        if !expr.contains('.') {
            return;
        }
        let (head, tail) = expr.split_once('.').unwrap();
        if let Some(dest) = f.imports.get(head) {
            let base = relative(file, path, dest);
            let mut prefix = base;
            for part in tail.split('.') {
                if !valid_module(part) {
                    break;
                }
                let next = format!("{prefix}.{part}");
                request_target(&next, project_modules, wanted_modules, pending_symbols);
                prefix = next;
            }
        }
    };
    for s in &f.sites {
        if !matches!(s.kind, SiteKind::Import | SiteKind::Alias | SiteKind::Text) {
            handle(&s.expr);
        }
    }
    for u in &f.units {
        for base in &u.bases {
            for r in dotted_refs(base) {
                handle(r);
            }
        }
        for (_, ty) in &u.params {
            for r in dotted_refs(ty) {
                handle(r);
            }
        }
        for r in dotted_refs(&u.returns) {
            handle(r);
        }
        for dec in &u.decorators {
            handle(dec);
        }
    }
}

/// Check whether two versions of a checkout Python file seed the exact same
/// on-demand dependency module and symbol requests via [`seed_project_refs`].
///
/// Uses `old`'s prepared `module` and `links` for both snapshots so relative
/// imports resolve identically before full linking runs.
///
/// Args:
/// - `path`: Checkout-relative path of the Python file.
/// - `old`: Previously linked file from the base snapshot.
/// - `new_file`: Newly parsed file for the same path.
/// - `project_modules`: Unprefixed module names belonging to the same project.
///
/// Returns:
/// `true` when [`seed_project_refs`] requests the identical `(wanted_modules, pending_symbols)` set.
pub(super) fn seed_refs_match(
    path: &str,
    old: &File,
    new_file: &File,
    project_modules: &BTreeSet<String>,
) -> bool {
    let mut old_wanted = BTreeSet::new();
    let mut old_pending = BTreeMap::new();
    seed_project_refs(
        path,
        old,
        project_modules,
        &mut old_wanted,
        &mut old_pending,
    );
    let mut probe = new_file.clone();
    probe.module.clone_from(&old.module);
    probe.links.clone_from(&old.links);
    let mut new_wanted = BTreeSet::new();
    let mut new_pending = BTreeMap::new();
    seed_project_refs(
        path,
        &probe,
        project_modules,
        &mut new_wanted,
        &mut new_pending,
    );
    old_wanted == new_wanted && old_pending == new_pending
}

/// Load reachable Python dependency declarations on demand from `search_roots`
/// and report missing-dependency coverage gaps.
///
/// When `search_roots` is non-empty:
/// - Reuses any still-reachable `@deps/*.py{,i}` entries already present in
///   `files` (on overlays) while dropping unreachable ones, and reads newly
///   needed declarations from `search_roots` via [`python_source`].
/// - Stops loading and records `"dependency declaration budget exhausted"` in
///   `gaps` if more than 2,048 dependency files would be loaded.
///
/// After loading, checks checkout Python files for unresolved non-stdlib
/// imports (skipping any import whose module or immediate parent module is
/// indexed, or whose top-level name passes [`is_python_stdlib`]): checks every
/// checkout Python file when `search_roots` is non-empty, and always checks
/// `__init__.py` / `__init__.pyi` package initializers even when no
/// `search_roots` are configured so broken package re-exports stay visible as
/// gaps. Never executes or imports Python code.
///
/// Args:
/// - `files`: Checkout files (and any cached `@deps/` entries), updated with reachable `@deps/` files.
/// - `settings`: Options object with optional `search_roots` directory array.
/// - `gaps`: Receives read failures, budget-exhaustion errors, and missing-dependency diagnostics.
/// - `pool`: Cross-view syntax cache for newly read dependency files.
///
/// Returns:
/// `Ok(())` on completion, or an error if any directory in `search_roots`
/// cannot be canonicalized.
pub(super) fn python(
    files: &mut Files,
    settings: &V,
    gaps: &mut Vec<V>,
    pool: &Pool,
) -> Result<()> {
    let roots = settings["search_roots"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(V::as_str)
        .map(|s| Path::new(s).canonicalize().map_err(|e| e.to_string()))
        .collect::<Result<Vec<_>>>()?;
    let python_file = |path: &str| path.ends_with(".py") || path.ends_with(".pyi");
    if !roots.is_empty() {
        let mut cached = Map::new();
        files.retain(|path, f| {
            if path.starts_with("@deps/") && python_file(path) {
                cached.insert(f.module.clone(), (path.clone(), f.clone()));
                return false;
            }
            true
        });
        let project_modules: BTreeSet<String> = files.values().map(|f| f.module.clone()).collect();
        let mut wanted_modules = BTreeSet::new();
        let mut pending_symbols: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for (path, f) in files.iter().filter(|(p, _)| python_file(p)) {
            for raw in imports(path, f) {
                request_target(
                    &raw,
                    &project_modules,
                    &mut wanted_modules,
                    &mut pending_symbols,
                );
            }
            seed_project_refs(
                path,
                f,
                &project_modules,
                &mut wanted_modules,
                &mut pending_symbols,
            );
        }

        let mut attempted_modules = project_modules.clone();
        let mut loaded: BTreeMap<String, (String, Arc<File>)> = BTreeMap::new();
        let mut processed_symbols: BTreeSet<(String, String)> = BTreeSet::new();
        let mut count = 0_usize;
        let mut budget_hit = false;

        loop {
            let mut progressed = false;
            while let Some(name) = wanted_modules.pop_first() {
                if !attempted_modules.insert(name.clone()) || !valid_module(&name) {
                    continue;
                }
                let found = match cached.remove(&name) {
                    Some(pair) => Some(pair),
                    None => match python_source(&roots, &name, pool) {
                        Ok(pair) => pair,
                        Err(e) => {
                            gaps.push(
                                json!({"path":format!("@deps/{name}"),"cause":e.to_string()}),
                            );
                            continue;
                        }
                    },
                };
                if let Some((path, f)) = found {
                    count += 1;
                    if count > 2048 {
                        gaps.push(
                            json!({"path":path,"cause":"dependency declaration budget exhausted"}),
                        );
                        budget_hit = true;
                        break;
                    }
                    loaded.insert(name, (path, f));
                    progressed = true;
                }
            }
            if budget_hit {
                break;
            }
            let ready: Vec<(String, Vec<String>)> = pending_symbols
                .iter()
                .filter(|(m, _)| loaded.contains_key(*m))
                .map(|(m, syms)| (m.clone(), syms.iter().cloned().collect()))
                .collect();
            for (mod_name, syms) in ready {
                pending_symbols.remove(&mod_name);
                let (path, file) = loaded[&mod_name].clone();
                for sym in syms {
                    if !processed_symbols.insert((mod_name.clone(), sym.clone())) {
                        continue;
                    }
                    follow_symbol(
                        &path,
                        &file,
                        &sym,
                        &project_modules,
                        &mut wanted_modules,
                        &mut pending_symbols,
                    );
                    progressed = true;
                }
            }
            if !progressed {
                break;
            }
        }
        for (_, (path, f)) in loaded {
            files.insert(path, f);
        }
    }
    let modules: BTreeSet<_> = files.values().map(|f| f.module.as_str()).collect();
    for (path, file) in files.iter() {
        if path.starts_with("@deps/") || !python_file(path) {
            continue;
        }
        // A package exposes bindings to unchanged consumers. Losing one is a
        // coverage gap even in a standalone project with no dependency roots.
        if roots.is_empty() && !path.ends_with("__init__.py") && !path.ends_with("__init__.pyi") {
            continue;
        }
        for name in imports(path, file).collect::<BTreeSet<_>>() {
            let parent = name.rsplit_once('.').map_or("", |p| p.0);
            let top = name.split('.').next().unwrap_or(&name);
            if modules.contains(name.as_str()) || modules.contains(parent) || is_python_stdlib(top)
            {
                continue;
            }
            gaps.push(json!({"path":path,"cause":"missing dependency declaration","name":name}));
        }
    }
    Ok(())
}
