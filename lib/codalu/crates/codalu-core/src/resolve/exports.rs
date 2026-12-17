//! Cross-file alias linking, Rust `impl` attachment, export checks, and spelling expansion.
//!
//! Imports and value aliases can rename a symbol at every hop, or bind conflicting
//! destinations across conditional branches (`if`/`else`, `try`/`except`). This module:
//! - Collects per-file imports, wildcard exports, and simple value aliases ([`collect`]).
//! - Links out-of-line and blanket Rust `impl` blocks onto their receiver types and traits
//!   ([`View::link_impls`]).
//! - Expands alias chains with bounded cycle detection ([`View::expand`], [`View::alias_choices`])
//!   and populates the reverse `spellings` index so renamed symbols remain searchable.
//! - Reports Python wildcard imports and broken public re-exports ([`View::index_exports`]).
//!
//! Ambiguous branches are retained in `alternatives` so reverse lookup searches every
//! possible destination, while forward expansion returns `"?"` so ambiguity never proves dispatch.

use super::{File, Map, Set, SiteKind, View, join, last, parent, relative};
use serde_json::{Value, json};
use std::sync::Arc;

/// Collect all import, wildcard-export, and simple value-alias bindings from one file,
/// deferring multi-hop expansion until every file's table is populated.
///
/// Ambiguous bindings (conflicting imports, an import overwritten by a local assignment,
/// a Python fallback `def` sharing an import's name, or a multi-branch value alias) store
/// `""` in `aliases` and record every candidate destination in `alternatives`.
///
/// Args:
/// - `path`: Checkout-relative path used to resolve relative imports and detect Python files.
/// - `file`: Linked file contributing its module name, `star_exports`, and `Facts`.
/// - `aliases`: Qualified-name alias table to extend.
/// - `alternatives`: Qualified-name map to extend with candidate destinations for ambiguous aliases.
pub(super) fn collect(
    path: &str,
    file: &File,
    aliases: &mut Map<String, String>,
    alternatives: &mut Map<String, Vec<String>>,
) {
    let f = &file.facts;
    for (name, dest) in &file.star_exports {
        aliases.insert(join(&file.module, name), dest.clone());
    }
    for (name, raw) in &f.imports {
        let key = join(&file.module, name);
        let mut dest = relative(file, path, raw);
        if let Some(options) = f.alternatives.get(name) {
            alternatives.insert(
                key.clone(),
                options
                    .iter()
                    .map(|raw| relative(file, path, raw))
                    .collect::<Vec<_>>(),
            );
        } else if f.types.contains_key(name) {
            // An assignment can replace an imported name. Retain its original
            // destination in the reverse index, but never use it as proof.
            alternatives.insert(key.clone(), vec![std::mem::take(&mut dest)]);
        }
        if (path.ends_with(".py") || path.ends_with(".pyi"))
            && f.units.iter().any(|u| u.name == *name)
        {
            // A fallback definition can share the name of an optional import.
            // Source order alone doesn't tell us which branch ran.
            let options = alternatives.entry(key.clone()).or_default();
            if !dest.is_empty() {
                options.push(std::mem::take(&mut dest));
            }
            options.push(key.clone());
        }
        aliases.insert(key, dest);
    }

    for (name, branches) in &f.value_aliases {
        let key = join(&file.module, name);
        let scope = parent(name);
        // A single `alias = target` adds one `=` entry to `f.types`; a second `=` entry
        // means another assignment (such as `alias = make()`) can overwrite the alias,
        // so treat the binding as ambiguous rather than unconditionally forwarding it.
        let ambiguous = branches.len() != 1
            || aliases.contains_key(&key)
            || f.types
                .get(name)
                .is_some_and(|values| values.iter().filter(|t| t.starts_with('=')).count() > 1);
        for raw in branches {
            let local = join(scope, raw.split('.').next().unwrap_or(raw));
            let reference = if !scope.is_empty()
                && (f.units.iter().any(|u| u.name == local)
                    || f.imports.contains_key(&local)
                    || f.value_aliases.contains_key(&local))
            {
                join(scope, raw)
            } else {
                raw.clone()
            };
            let head = raw.split('.').next().unwrap_or(raw);
            let dest = if path.ends_with(".rs")
                && (raw.starts_with('.')
                    || matches!(head, "crate" | "std" | "core" | "alloc")
                    || file.links.contains_key(head))
            {
                relative(file, path, raw)
            } else {
                join(&file.module, &reference)
            };
            if ambiguous {
                let previous = aliases.insert(key.clone(), String::new());
                let options = alternatives.entry(key.clone()).or_default();
                options.extend(previous.filter(|p| !p.is_empty()));
                options.push(dest);
            } else {
                aliases.insert(key.clone(), dest);
            }
        }
    }
}

impl View {
    /// Attach out-of-line Rust `impl` blocks to their receiver types, record per-method
    /// trait contracts for UFCS disambiguation, and propagate bounded blanket impls
    /// (`impl<T: Bound> Trait for T`) to matching types.
    ///
    /// Runs in three passes:
    /// 1. Concrete out-of-line `impl` blocks: links receiver bases, `impl_owners`,
    ///    `trait_impl_methods`, and member aliases (flagging duplicate inherent methods).
    /// 2. `impl_traits`: records `impl_contracts` and `trait_impl_methods` for all trait
    ///    methods, including same-file impls and impls for external types absent from `bases`.
    /// 3. Blanket impls: fixed-point propagation (up to 8 rounds) so chained blanket impls
    ///    attach trait bases and fallback method aliases without creating hierarchy cycles.
    pub(super) fn link_impls(&mut self) {
        // Pass 1: concrete out-of-line impl blocks. Process inherent impls before trait
        // impls so cross-file inherent methods take precedence over trait impls on dot calls
        // without clobbering `defs` with empty collision markers.
        let mut blanket_blocks = vec![];
        let mut concrete_trait_blocks = vec![];
        let mut inherent_aliases: Set<String> = Set::new();
        for (path, file) in &self.files {
            for (block_idx, block) in file.facts.impl_blocks.iter().enumerate() {
                if !block.blanket_bounds.is_empty() {
                    blanket_blocks.push((path.clone(), block_idx));
                    continue;
                }
                if block.contract.is_some() {
                    concrete_trait_blocks.push((path.clone(), block_idx));
                    continue;
                }
                let class = self.resolve_name(file, &block.scope, &block.receiver, true);
                if !self.bases.contains_key(&class) {
                    continue;
                }
                for &index in &block.methods {
                    let method = &file.facts.units[index];
                    let id = join(&file.module, &method.name);
                    let m = last(&method.name);
                    let member = join(&class, m);
                    if id == member {
                        continue;
                    }
                    Arc::make_mut(&mut self.impl_owners).insert(id.clone(), class.clone());
                    if self.defs.contains_key(&member) || !inherent_aliases.insert(member.clone()) {
                        self.gaps.push(json!({"path":path, "name":member,
                            "cause":"multiple Rust implementations with the same member name"}));
                        Arc::make_mut(&mut self.aliases).insert(member, String::new());
                    } else {
                        Arc::make_mut(&mut self.aliases).insert(member, id);
                    }
                }
            }
        }
        for (path, block_idx) in concrete_trait_blocks {
            let file = &self.files[&path];
            let block = &file.facts.impl_blocks[block_idx];
            let class = self.resolve_name(file, &block.scope, &block.receiver, true);
            if !self.bases.contains_key(&class) {
                continue;
            }
            let Some(contract_id) = block
                .contract
                .as_ref()
                .map(|raw| self.resolve_name(file, &block.scope, raw, true))
            else {
                continue;
            };
            let bases = Arc::make_mut(&mut self.bases).get_mut(&class).unwrap();
            if !bases.contains(&contract_id) {
                bases.push(contract_id.clone());
            }
            for &index in &block.methods {
                let method = &file.facts.units[index];
                let id = join(&file.module, &method.name);
                let m = last(&method.name);
                let member = join(&class, m);
                Arc::make_mut(&mut self.trait_impl_methods)
                    .entry((class.clone(), contract_id.clone(), m.to_owned()))
                    .or_insert_with(|| id.clone());
                if id == member {
                    continue;
                }
                Arc::make_mut(&mut self.impl_owners).insert(id.clone(), class.clone());
                if self.defs.contains_key(&member) || inherent_aliases.contains(&member) {
                    continue;
                }
                if self.aliases.contains_key(&member) {
                    Arc::make_mut(&mut self.aliases).insert(member, String::new());
                } else {
                    Arc::make_mut(&mut self.aliases).insert(member, id);
                }
            }
        }
        // Pass 2: record resolved trait contracts for all same-file and cross-file trait methods.
        let mut contracts = Vec::new();
        for file in self.files.values() {
            for (local_method, raw_trait) in &file.facts.impl_traits {
                let id = join(&file.module, local_method);
                // `local_method` is `<scope>.<Type>.<method>`; two `parent` steps recover `<scope>`.
                let scope = parent(parent(local_method));
                let trait_id = self.resolve_name(file, scope, raw_trait, true);
                let class = self.declaring_type(&id).to_owned();
                contracts.push((id, class, trait_id));
            }
        }
        for (id, class, trait_id) in contracts {
            Arc::make_mut(&mut self.impl_contracts).insert(id.clone(), trait_id.clone());
            if self.bases.contains_key(&class) {
                let m = last(&id).to_owned();
                Arc::make_mut(&mut self.trait_impl_methods)
                    .entry((class, trait_id, m))
                    .or_insert(id);
            }
        }
        // Pass 3: bounded blanket impls (`impl<T: Bound> Trait for T`).
        // Iterate up to 8 rounds so chained blankets (`A -> B -> C`) converge while
        // bounding work on pathological trait graphs.
        if blanket_blocks.is_empty() {
            return;
        }
        for _ in 0..8 {
            let mut changed = false;
            let all_types: Vec<String> = self.bases.keys().cloned().collect();
            for (path, block_idx) in &blanket_blocks {
                let file = &self.files[path];
                let block = &file.facts.impl_blocks[*block_idx];
                let bounds: Vec<String> = block
                    .blanket_bounds
                    .iter()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true))
                    .collect();
                if bounds.is_empty() {
                    continue;
                }
                let methods: Vec<String> = block
                    .methods
                    .iter()
                    .map(|&idx| join(&file.module, &file.facts.units[idx].name))
                    .collect();
                // Require every indexed (or local crate-scoped) trait bound to match via
                // `ancestors`. External auto-traits / derivable bounds (`Send`, `Sync`,
                // `Clone`, etc. absent from `bases`) must not rule out matching types.
                let mut indexed_bounds = Vec::new();
                let mut has_external_bound = false;
                for b in &bounds {
                    if self.bases.contains_key(b)
                        || b.starts_with("crate.")
                        || b.contains("::crate.")
                    {
                        indexed_bounds.push(b.as_str());
                    } else {
                        has_external_bound = true;
                    }
                }
                if indexed_bounds.is_empty() {
                    if has_external_bound {
                        for id in &methods {
                            self.external_blanket_methods.insert(last(id).to_owned());
                        }
                    }
                    continue;
                }
                let contract = block
                    .contract
                    .as_ref()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true));
                for ty in &all_types {
                    // Never attach a trait to itself or create a base cycle when a trait
                    // itself satisfies the blanket's bounds.
                    if contract.as_ref() == Some(ty) {
                        continue;
                    }
                    let ancestors = self.ancestors(ty);
                    if !indexed_bounds
                        .iter()
                        .all(|b| ancestors.iter().any(|a| a == b))
                    {
                        continue;
                    }
                    drop(ancestors);
                    if let Some(ref contract_id) = contract {
                        if !self.ancestors(contract_id).iter().any(|a| a == ty) {
                            let bases = Arc::make_mut(&mut self.bases).get_mut(ty).unwrap();
                            if !bases.contains(contract_id) {
                                bases.push(contract_id.clone());
                                changed = true;
                            }
                        }
                        for id in &methods {
                            let m = last(id);
                            Arc::make_mut(&mut self.trait_impl_methods)
                                .entry((ty.clone(), contract_id.clone(), m.to_owned()))
                                .or_insert_with(|| id.clone());
                            // Inherent and concrete impl methods take precedence over blanket methods.
                            let member = join(ty, m);
                            if !self.defs.contains_key(&member)
                                && !self.aliases.contains_key(&member)
                            {
                                Arc::make_mut(&mut self.aliases).insert(member, id.clone());
                            }
                        }
                    }
                }
            }
            if !changed {
                break;
            }
        }
    }

    /// Build the reverse spelling index and report unresolvable public names.
    /// Keep the endpoints of conditional bindings so a later edit to just
    /// one branch can trigger a review.
    ///
    /// Args:
    /// - `alternatives`: Unexpanded destinations for each ambiguous alias.
    ///
    /// Returns:
    /// Terminal destinations of ambiguous aliases, possibly partial if
    /// the view also reports an alias budget gap.
    pub(super) fn index_exports(
        &mut self,
        alternatives: &Map<String, Vec<String>>,
    ) -> Map<String, Set<String>> {
        let mut conditional = Map::new();
        for key in self.aliases.keys() {
            let result = self.bounded_expansion(key);
            let exhausted = result.is_none();
            let dest = result.unwrap_or_else(|| "?".into());
            let choices = if dest == "?" {
                let (names, limited) = self.alias_choices(key, alternatives);
                if limited || exhausted {
                    let mut owner = parent(key);
                    while !owner.is_empty() && !self.defs.contains_key(owner) {
                        owner = parent(owner);
                    }
                    let path = self.defs.get(owner).map(|(path, _)| path);
                    self.gaps.push(json!({"path":path,"name":key,"cause":"alias cycle or lookup budget exhausted"}));
                }
                if !names.is_empty() {
                    conditional.insert(key.clone(), names.clone());
                }
                names
            } else {
                Set::from([dest])
            };
            for dest in choices {
                if last(key) != last(&dest) {
                    Arc::make_mut(&mut self.spellings)
                        .entry(dest)
                        .or_default()
                        .insert(last(key).to_owned());
                }
            }
        }
        for (path, file) in &self.files {
            if !path.starts_with("@deps/")
                && (path.ends_with(".py") || path.ends_with(".pyi"))
                && file.facts.imports.contains_key("*")
            {
                self.gaps
                    .push(json!({"path":path,"cause":"unresolved wildcard import"}));
            }
        }
        let start = self.gaps.len();
        let export_gaps = self.package_export_gaps();
        self.gaps.extend(export_gaps);
        self.export_gaps_span = (start, self.gaps.len());
        conditional
    }

    /// Check whether a top-level Python module name belongs to the Python standard
    /// library or `typing_extensions`, matching `codalu-cli`'s dependency discovery.
    ///
    /// Args:
    /// - `top`: Leading module segment (before the first `.`).
    ///
    /// Returns:
    /// `true` when `top` names a standard library package or `typing_extensions`.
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

    /// Check for a qualified call such as `api.save()` in a module that
    /// imported a namespace. Reading `api.os` to patch a dependency doesn't
    /// by itself establish that the module exports a callable named `os`.
    ///
    /// Args:
    /// - `client`: Importing file with its own local bindings.
    /// - `module`: Qualified ID of the forwarding module.
    /// - `name`: Member it may have forwarded.
    ///
    /// Returns:
    /// True if a call or decorator resolves the receiver to this module.
    fn calls_export(&self, client: &File, module: &str, name: &str) -> bool {
        let Some(indices) = client.facts.uses.get(name) else {
            return false;
        };
        indices.iter().any(|index| {
            let site = &client.facts.sites[*index as usize];
            if !matches!(site.kind, SiteKind::Call | SiteKind::Decorate) {
                return false;
            }
            let scope = client.facts.scope_name(site.scope);
            site.expr
                .rsplit_once('.')
                .is_some_and(|(base, _)| self.resolve(client, scope, base) == module)
        })
    }

    /// Compute coverage gaps for broken public Python re-exports.
    ///
    /// Verifies top-level imported names that act as public exports: every import in a
    /// package initializer (`__init__.py` / `__init__.pyi`), plus any import in an ordinary
    /// module that another file re-imports or calls through the module namespace. Re-exported
    /// names from external Python standard-library modules (`is_python_stdlib`) and missing
    /// provider modules in package initializers are exempt. Kept side-effect-free so
    /// [`View::refresh`] can recompute it whenever edited files add or remove `calls_export`
    /// consumers.
    ///
    /// Returns:
    /// List of JSON gap objects in deterministic file and import order.
    pub(super) fn package_export_gaps(&self) -> Vec<Value> {
        let mut gaps = vec![];
        // Assigning an imported constant to a local variable or class field
        // doesn't make its source module depend on a second export. Require
        // an actual import or a use via an imported namespace.
        let mut consumers: Map<&str, Vec<&File>> = Map::new();
        for file in self.files.values() {
            for local in file.facts.imports.keys() {
                let id = join(&file.module, local);
                if let Some(dest) = self.aliases.get(&id)
                    && dest != &id
                    && parent(dest) != file.module
                {
                    consumers.entry(dest).or_default().push(file);
                }
            }
        }
        for (path, file) in &self.files {
            if path.starts_with("@deps/") || !(path.ends_with(".py") || path.ends_with(".pyi")) {
                continue;
            }
            let initializer = matches!(
                path.rsplit('/').next(),
                Some("__init__.py" | "__init__.pyi")
            );
            for name in file.facts.imports.keys() {
                if name == "*" || name.contains('.') {
                    continue;
                }
                let public = join(&file.module, name);
                if !initializer
                    && !consumers.contains_key(public.as_str())
                    && !consumers.get(file.module.as_str()).is_some_and(|clients| {
                        clients
                            .iter()
                            .any(|client| self.calls_export(client, &file.module, name))
                    })
                {
                    continue;
                }
                if self
                    .aliases
                    .get(&public)
                    .is_some_and(|next| next != &public && self.aliases.contains_key(next))
                {
                    // Report the failed link in the module that declares it.
                    continue;
                }
                let destination = self.expand(&public);
                if self.defs.contains_key(&destination) {
                    continue;
                }
                if destination != "?" {
                    let Some((provider, _)) = self.defs.get(parent(&destination)) else {
                        let top = parent(&destination).split('.').next().unwrap_or("");
                        if !initializer && !Self::is_python_stdlib(top) {
                            gaps.push(json!({"path":path,"name":public,"destination":destination,
                                "cause":"missing re-export provider"}));
                        }
                        continue;
                    };
                    let facts = &self.files[provider].facts;
                    if facts.types.contains_key(last(&destination))
                        || facts.type_aliases.contains_key(last(&destination))
                        || facts.type_bounds.contains_key(last(&destination))
                    {
                        continue;
                    }
                }
                gaps.push(json!({"path":path,"name":public,"destination":destination,
                    "cause":"unresolved package export"}));
            }
        }
        gaps
    }

    /// Keep Rust module paths separate from values. A crate can define a
    /// module `load` and re-export `load::load` as a function called `load`.
    /// Rewriting the module prefix as a function would expand it forever.
    ///
    /// Args:
    /// - `prefix`: Alias that is also a prefix of the spelling being resolved.
    /// - `name`: Complete spelling, possibly the alias itself.
    ///
    /// Returns:
    /// True when another path component follows an indexed Rust module.
    fn rust_module_prefix(&self, prefix: &str, name: &str) -> bool {
        prefix.len() < name.len()
            && self.defs.get(prefix).is_some_and(|(path, i)| {
                path.ends_with(".rs") && self.files[path].facts.units[*i].kind == "module"
            })
    }

    /// Expand an alias into all terminal spellings reachable across ambiguous branches,
    /// so reverse lookup can search every candidate without proving dispatch.
    ///
    /// Stops at out-of-line Rust `impl` methods (`impl_owners`) and Rust module prefixes
    /// to avoid misrouting through a local import rename, and stops once `seen` exceeds
    /// 1,024 distinct spellings (returning partial results with `limited = true`).
    ///
    /// Args:
    /// - `id`: Qualified name to expand.
    /// - `alternatives`: Candidate destinations for ambiguous aliases.
    ///
    /// Returns:
    /// `(spellings, limited)` where `limited` is true if the 1,024-name budget was exceeded.
    fn alias_choices(
        &self,
        id: &str,
        alternatives: &Map<String, Vec<String>>,
    ) -> (Set<String>, bool) {
        let mut queue = vec![id.to_owned()];
        let mut seen = Set::new();
        let mut result = Set::new();
        while let Some(n) = queue.pop() {
            if !seen.insert(n.clone()) {
                continue;
            }
            if seen.len() > 1024 {
                return (result, true);
            }
            if self.impl_owners.contains_key(&n) {
                result.insert(n);
                continue;
            }
            let mut prefix = n.as_str();
            loop {
                if let Some(dest) = self.aliases.get(prefix) {
                    if self.rust_module_prefix(prefix, &n) {
                        result.insert(n);
                    } else if let Some(options) = alternatives.get(prefix) {
                        for choice in options {
                            if choice == prefix {
                                // The local definition is itself a terminal choice.
                                result.insert(n.clone());
                            } else {
                                queue.push(format!("{}{}", choice, &n[prefix.len()..]));
                            }
                        }
                    } else if !dest.is_empty() {
                        queue.push(format!("{}{}", dest, &n[prefix.len()..]));
                    }
                    break;
                }
                if !prefix.contains('.') {
                    result.insert(n);
                    break;
                }
                prefix = parent(prefix);
            }
        }
        (result, false)
    }

    /// Resolve re-exports and renamed modules, preserving any unbound suffix.
    /// The longest alias prefix takes precedence at each step.
    ///
    /// Args:
    /// - `n`: Name in the view's qualified namespace.
    ///
    /// Returns:
    /// Terminal spelling, possibly external, or `?` after ambiguity or 32 rewrites.
    pub(super) fn expand(&self, n: &str) -> String {
        self.bounded_expansion(n).unwrap_or_else(|| "?".into())
    }

    /// Rewrite `n` through `aliases` (longest matching prefix at each step), distinguishing
    /// ambiguous bindings from cycle/budget exhaustion.
    ///
    /// Stops immediately on out-of-line Rust `impl` methods (`impl_owners`), Rust module
    /// prefixes, or a self-alias that points to a real definition in `defs`. An empty alias
    /// or a self-alias absent from `defs` returns `Some("?")`; exceeding 32 hops returns `None`.
    ///
    /// Args:
    /// - `n`: Qualified name whose longest alias prefix is rewritten at each hop.
    ///
    /// Returns:
    /// `Some(resolved)` on clean termination, `Some("?")` on ambiguity, or `None` after 32 hops.
    fn bounded_expansion(&self, n: &str) -> Option<String> {
        let mut cur = n.to_string();
        for _ in 0..32 {
            // Its lexical parent may import the receiver under a different
            // name. Rewriting that prefix here would return to the type path.
            if self.impl_owners.contains_key(&cur) {
                return Some(cur);
            }
            let mut key = cur.as_str();
            loop {
                if let Some(a) = self.aliases.get(key) {
                    if self.rust_module_prefix(key, &cur) || a == key && self.defs.contains_key(key)
                    {
                        return Some(cur);
                    }
                    if a.is_empty() || a == key {
                        return Some("?".into());
                    }
                    cur = format!("{}{}", a, &cur[key.len()..]);
                    break;
                }
                if !key.contains('.') {
                    return Some(cur);
                }
                key = parent(key);
            }
        }
        None
    }
}
