//! Read Python declarations on demand for imports the checkout doesn't supply.
//!
//! A stub can tell us the contract of a base class even when the package
//! isn't part of the review. Dependencies live under synthetic `@deps/`
//! paths. Their declarations participate in lookup, but their uses don't
//! become review sites. The worker reads source and never imports it.
//!
//! Loading is symbol-driven: only modules directly imported by project files
//! and the re-exports, bases or return types needed for symbols the project
//! actually references are read from `search_roots`, avoiding transitive crawls
//! of unrelated internals inside a virtualenv.

use super::{Arc, File, Files, Map, Path, PathBuf, Pool, Result, V, json, parse};
use codalu_core::{SiteKind, resolve::relative};
use std::collections::{BTreeMap, BTreeSet};

/// Recognize Python standard library top-level module names (plus `typing_extensions`).
/// If stubs for these exist in `search_roots` they are still loaded on demand,
/// but their absence in a third-party `site-packages` directory doesn't produce
/// spurious missing-dependency coverage gaps.
///
/// Args:
/// - `top`: Leading module component before any dot.
///
/// Returns:
/// True when `top` names a Python standard library module or `typing_extensions`.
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

/// Check that a dotted module spelling contains only valid Python identifier segments.
///
/// Args:
/// - `name`: Candidate dotted module name.
///
/// Returns:
/// True when every dot-separated component is a non-empty alphanumeric/underscore name.
fn valid_module(name: &str) -> bool {
    !name.is_empty()
        && name
            .split('.')
            .all(|n| !n.is_empty() && n.chars().all(|c| c.is_alphanumeric() || c == '_'))
}

/// Extract identifier tokens from a type annotation or base expression so
/// on-demand dependency resolution can follow referenced symbols.
///
/// Args:
/// - `expr`: Raw annotation or base spelling.
///
/// Returns:
/// Iterator over dotted identifier chains such as `pkg.Base` or `Base`.
fn dotted_refs(expr: &str) -> impl Iterator<Item = &str> {
    expr.split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '.'))
        .map(|s| s.trim_matches('.'))
        .filter(|s| !s.is_empty() && !s.chars().next().unwrap().is_ascii_digit())
}

/// Return the import paths relevant to declaration discovery. An edit
/// that only moves an import within the file doesn't change its spelling.
///
/// Args:
/// - `file`: Source whose syntax to inspect, before or after linking.
///
/// Returns:
/// An iterator over the adapter's raw import and alias spellings, in site order.
pub(super) fn import_sites(file: &File) -> impl Iterator<Item = &str> {
    file.facts
        .sites
        .iter()
        .filter(|s| matches!(s.kind, SiteKind::Import | SiteKind::Alias))
        .map(|s| s.expr.as_str())
}

/// Identify module candidates needed for lookup. `import a.b` binds `a`
/// but can require reading the declarations of `a.b` as well.
///
/// Args:
/// - `path`: Path of the importing file.
/// - `file`: Syntax and module assigned to the importer.
///
/// Returns:
/// Import spellings resolved relative to the file. Repetitions and symbols are possible.
fn imports<'a>(path: &'a str, file: &'a File) -> impl Iterator<Item = String> + 'a {
    import_sites(file).map(|name| relative(file, path, name))
}

/// Locate and read the preferred Python declaration for one import.
/// Prefer stubs within each root. Skip candidates that resolve outside it.
///
/// Args:
/// - `roots`: Canonical search directories, in priority order.
/// - `name`: Dotted module name with identifier components.
/// - `pool`: Syntax available for reuse.
///
/// Returns:
/// A synthetic path and file, `None` on a miss, or an I/O error. Syntax gaps stay on the file.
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

/// Queue a dotted import target (either a module itself or `module.symbol`)
/// and its parent package chain for on-demand loading.
///
/// Args:
/// - `raw`: Fully qualified dotted target resolved from an import or attribute.
/// - `project_modules`: Modules already supplied by the checkout.
/// - `wanted_modules`: Set of dependency modules to load on disk.
/// - `pending_symbols`: Per-module symbols whose definitions/re-exports must be followed.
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
    // Queue parent packages so `pkg.sub` has its package root available.
    let mut prefix = raw;
    while let Some((head, _)) = prefix.rsplit_once('.') {
        if !project_modules.contains(head) {
            wanted_modules.insert(head.to_owned());
        }
        prefix = head;
    }
}

/// Follow one requested symbol inside a loaded `@deps/` file to enqueue only
/// the re-exports, base classes, aliases or return types needed for it.
///
/// Args:
/// - `path`: Synthetic `@deps/` path of the loaded dependency file.
/// - `file`: Loaded dependency file.
/// - `sym`: Requested symbol name (or `"*"` for a wildcard import).
/// - `project_modules`: Modules already supplied by the checkout.
/// - `wanted_modules`: Queue of dependency modules to load.
/// - `pending_symbols`: Queue of `(module, symbol)` pairs to inspect.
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

/// Resolve a dotted identifier referenced inside a `@deps/` file (such as a base
/// class or alias RHS) and enqueue the module/symbol that defines it.
///
/// Args:
/// - `path`: Synthetic `@deps/` path of the file containing `reference`.
/// - `file`: Loaded dependency file.
/// - `reference`: Bare or dotted identifier spelling.
/// - `project_modules`: Modules already supplied by the checkout.
/// - `wanted_modules`: Queue of dependency modules to load.
/// - `pending_symbols`: Queue of `(module, symbol)` pairs to inspect.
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

/// Seed symbol requests from qualified expressions (such as `dep.Base` after
/// `import dep`) in a project file so `import pkg` loads only referenced symbols.
///
/// Args:
/// - `path`: Checkout path of the project file.
/// - `file`: Parsed project file.
/// - `project_modules`: Modules already supplied by the checkout.
/// - `wanted_modules`: Queue of dependency modules to load.
/// - `pending_symbols`: Queue of `(module, symbol)` pairs to inspect.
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

/// Provide the declarations needed by the project's imports on demand. An overlay
/// keeps reachable dependency contents already in its base and reads newly
/// needed ones from the supplied directories. Check for missing providers
/// in package initializers even without search roots. Finding a module
/// doesn't establish which names it exports.
///
/// Args:
/// - `files`: Project files and any dependency entries to refresh.
/// - `settings`: Options with ordered dependency directories.
/// - `gaps`: Receives lookup and read failures or exhaustion of the 2,048-file limit.
/// - `pool`: Previously parsed syntax available for reuse.
///
/// Returns:
/// Success, or an error when a configured search directory can't be resolved.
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
        if !settings["search_roots"].is_array()
            && !path.ends_with("__init__.py")
            && !path.ends_with("__init__.pyi")
        {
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
