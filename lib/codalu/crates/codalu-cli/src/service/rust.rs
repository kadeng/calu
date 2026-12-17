//! Link Rust crate roots, `#[path]` modules, child modules, `include!` checks,
//! and inter-project crate imports against one snapshot without reading `Cargo.toml`.
//!
//! Rust allows multiple modules to point to the same source file via `#[path]`,
//! and `#[path]` selects any indexed file in the checkout even if the importing
//! project did not list the other project in `depends_on`. Resolution uses only
//! paths already present in the view and never performs additional filesystem
//! reads.

use super::{Arc, BTreeSet, Files, Map, Path, V, json};
use crate::protocol::Project;
use codalu_core::{Facts, SiteKind, join, resolve::indexed_path};

/// Yield literal file paths passed to Rust `include!(...)` invocations.
///
/// Excludes `include_str!` and `include_bytes!`, which legitimately reference
/// non-Rust data files outside the source index. Used both to report missing
/// Rust code includes and by `Layout::restore_links` to detect edits that could
/// change those gaps.
///
/// Args:
/// - `facts`: Extracted syntax facts for one Rust source file.
///
/// Returns:
/// Iterator of literal path strings from `include!` sites, in source order.
pub(super) fn includes(facts: &Facts) -> impl Iterator<Item = &str> {
    facts
        .sites
        .iter()
        .filter(|s| {
            s.kind == SiteKind::Include && s.args.first().is_some_and(|arg| arg == "include")
        })
        .map(|s| s.expr.as_str())
}

/// Extract `..`-prefixed relative Rust `super::` token references from an
/// arbitrary type or expression spelling into `out`.
///
/// Args:
/// - `text`: Raw or normalized expression, type, or path string from `Facts`.
/// - `out`: Destination set receiving distinct `..`-prefixed path strings.
fn collect_super_tokens(text: &str, out: &mut BTreeSet<String>) {
    if text.starts_with("..") {
        out.insert(text.to_owned());
    }
    let bytes = text.as_bytes();
    let mut i = 0;
    while i + 2 <= bytes.len() {
        if bytes[i..].starts_with(b"..")
            && (i == 0 || {
                let prev = text[..i].chars().next_back().unwrap();
                !(prev.is_alphanumeric() || matches!(prev, '_' | '.'))
            })
        {
            let mut end = i + 2;
            while end < bytes.len() && bytes[end] == b'.' {
                end += 1;
            }
            let ident_start = end;
            while end < bytes.len() {
                let ch = text[end..].chars().next().unwrap();
                if ch.is_alphanumeric() || matches!(ch, '_' | '.') {
                    end += ch.len_utf8();
                } else {
                    break;
                }
            }
            if end > ident_start {
                let tok = text[i..end].trim_end_matches('.');
                if tok.starts_with("..") && tok.len() > 2 {
                    out.insert(tok.to_owned());
                }
            }
            i = end;
        } else {
            i += 1;
        }
    }
}

/// Collect every `..`-prefixed `super::` reference inside one Rust file's [`Facts`].
///
/// Used both to populate `File::links` for `#[path]`-mounted files and by
/// `Layout::restore_links` to detect edits that introduce or remove `super::`
/// lookups in a mounted file.
///
/// Args:
/// - `facts`: Extracted syntax facts for one Rust source file.
///
/// Returns:
/// Sorted set of `..`-prefixed path spellings referenced by `facts`.
pub(super) fn super_refs(facts: &Facts) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    for raw in facts
        .imports
        .values()
        .chain(facts.alternatives.values().flatten())
    {
        collect_super_tokens(raw, &mut out);
    }
    for s in &facts.sites {
        collect_super_tokens(&s.expr, &mut out);
        if let Some(q) = &s.qualifier {
            collect_super_tokens(q, &mut out);
        }
    }
    for u in &facts.units {
        for b in &u.bases {
            collect_super_tokens(b, &mut out);
        }
        for (_, ty) in &u.params {
            collect_super_tokens(ty, &mut out);
        }
        collect_super_tokens(&u.returns, &mut out);
    }
    for ty in facts
        .types
        .values()
        .flatten()
        .chain(facts.type_bounds.values())
        .chain(facts.value_aliases.values().flatten())
        .chain(facts.impl_traits.values().map(|(_, t)| t))
    {
        collect_super_tokens(ty, &mut out);
    }
    for block in &facts.impl_blocks {
        collect_super_tokens(&block.receiver, &mut out);
        if let Some(c) = &block.contract {
            collect_super_tokens(c, &mut out);
        }
        for b in &block.blanket_bounds {
            collect_super_tokens(b, &mut out);
        }
    }
    out
}

/// Yield inline `mod name { ... }` unit names declared in one Rust file.
///
/// Args:
/// - `facts`: Extracted syntax facts for one Rust source file.
///
/// Returns:
/// Set of file-local inline module names.
pub(super) fn inline_modules(facts: &Facts) -> BTreeSet<&str> {
    facts
        .units
        .iter()
        .filter(|u| u.kind == "module")
        .map(|u| u.name.as_str())
        .collect()
}

/// Compute the local `crate::` root module name for a prepared Rust file.
///
/// Integration test files (`is_test == true`) are each their own crate root,
/// `bin/<name>` binary crates isolate under `bin.<name>` (optionally prefixed
/// with `<project>::`), and `lib.rs` / `main.rs` crates use their leading
/// `"crate"` or `"binary"` root segment.
///
/// Args:
/// - `module`: Prepared module name (possibly prefixed with `<project>::`).
/// - `is_test`: `true` when the file lives under a configured test root.
///
/// Returns:
/// Borrowed slice naming the file's local `crate::` root.
pub(super) fn crate_root(module: &str, is_test: bool) -> &str {
    if is_test {
        return module;
    }
    let (project, unprefixed) = module.split_once("::").unwrap_or(("", module));
    if let Some(rest) = unprefixed.strip_prefix("bin.") {
        let bin_name = rest.split('.').next().unwrap_or(rest);
        let prefix_len = if project.is_empty() {
            0
        } else {
            project.len() + 2
        } + 4
            + bin_name.len();
        return &module[..prefix_len];
    }
    module.split('.').next().unwrap()
}

/// Resolve a synthetic `#[path = "..."]` import key emitted by `codalu-rust`
/// into a normalized checkout-relative path without touching disk.
///
/// `codalu-rust` tags out-of-line module attributes with `@path/<lit>` (resolved
/// relative to `path`'s directory) and attributes inside inline `mod foo { ... }`
/// blocks with `@inline/<mod_path>/<lit>`. Matching rustc's module-file rules,
/// inline modules inside non-root files such as `src/api.rs` resolve relative to
/// `src/api/`, whereas crate roots (`lib.rs`, `main.rs`), `mod.rs`, `bin/*.rs`
/// binary crates, and integration-test roots (`test == true`, which are each
/// their own crate root) resolve directly from the file's own directory.
///
/// Args:
/// - `root`: Canonical checkout root directory.
/// - `path`: Checkout-relative path of the file declaring the module.
/// - `key`: Raw import destination from `File.facts.imports`.
/// - `test`: `true` when `path` belongs to a test root (an integration-test crate).
/// - `is_bin_root`: `true` when `path` is a top-level `bin/<name>.rs` binary crate root.
///
/// Returns:
/// `Some(checkout_key)` for `@path/` and `@inline/` keys (or `Some("")` when
/// the path escapes `root`), or `None` for ordinary non-`#[path]` imports.
fn module_path(
    root: &Path,
    path: &str,
    key: &str,
    test: bool,
    is_bin_root: bool,
) -> Option<String> {
    let file = Path::new(path);
    let mut directory = file.parent()?.to_path_buf();
    let literal = if let Some(raw) = key.strip_prefix("@path/") {
        raw
    } else {
        let raw = key.strip_prefix("@inline/")?;
        if !test
            && !is_bin_root
            && !matches!(file.file_name()?.to_str()?, "main.rs" | "mod.rs" | "lib.rs")
        {
            directory.push(file.file_stem()?);
        }
        raw
    };
    Some(indexed_path(root, &directory, literal).unwrap_or_default())
}

/// Logical parent and crate root recorded for a file mounted via `#[path = "..."]`.
#[derive(Clone, PartialEq, Eq)]
struct Mount {
    /// Logical Rust parent module of the `#[path]`-mounted file.
    parent_module: String,
    /// Local `crate::` root of the declaring crate.
    crate_root: String,
    /// Owning project name (`""` in single-project mode).
    project: String,
}

/// Whether a file's `#[path]` mount point is unambiguous or mounted at multiple places.
enum MountInfo {
    /// Mounted from a single logical parent module and crate root.
    Unique(Mount),
    /// Mounted from multiple distinct parent modules or crate roots.
    Ambiguous,
}

/// Walk upward from `scope` to find the nearest enclosing inline `mod` name (or
/// `""` at file root).
///
/// Args:
/// - `name`: File-local scoped import key (for example `"inner.run.f"` or `"b"`).
/// - `inline_mods`: Set of inline `mod` unit names defined in the file.
///
/// Returns:
/// Nearest enclosing inline module name, or `""` when the import sits at file root.
fn enclosing_mod<'a>(name: &'a str, inline_mods: &BTreeSet<&str>) -> &'a str {
    let mut scope = name.rsplit_once('.').map_or("", |p| p.0);
    while !scope.is_empty() && !inline_mods.contains(scope) {
        scope = scope.rsplit_once('.').map_or("", |p| p.0);
    }
    scope
}

/// Populate `File::links` and report Rust-specific coverage gaps for every
/// `.rs` file in `files` without reading `Cargo.toml`.
///
/// For each Rust file, clears prior links and wires up:
/// 1. `"crate"` to the file's local crate root (each integration-test file and
///    each `bin/*` binary crate is its own crate root; `main.rs` next to `lib.rs`
///    uses its `"binary"` root).
/// 2. Explicit `#[path = "..."]` declarations (`@path/` and `@inline/`),
///    binding both the raw key and (within the declaring scope) the child module
///    name to the target module, or recording a `"Rust module path not indexed"`
///    gap and binding `"?"` so later lookup does not misresolve under `crate::`.
///    Also binds `..`-prefixed `super::` references inside `#[path]`-mounted files
///    to their logical parent module (or clears and emits a gap if mounted at
///    multiple distinct locations).
/// 3. Literal `include!` checks, recording `"included Rust source not indexed"`
///    when the target is outside the checkout or absent from `files`.
/// 4. Local child submodules (`use bar as b;` in `foo.rs` or `use child::f;`
///    inside an inline `mod`, including inline `#[path]` child modules),
///    preferring the enclosing module's child over a root-level sibling.
/// 5. External crate imports from `projects[project].depends_on` — plus the
///    project's own library crate for `binary` (`main.rs` + its submodules),
///    `bin/*` binary crates, and integration-test files — normalizing hyphens
///    to underscores (`my-crate` -> `my_crate`). Collisions between distinct
///    targets clear the link and emit an `"ambiguous crate import"` gap.
///
/// Args:
/// - `checkout`: Canonical checkout root used to normalize `#[path]` and `include!` literals.
/// - `projects`: Configured project namespaces and their `depends_on` edges.
/// - `files`: Indexed files whose `.rs` entries already have their project-prefixed module names.
/// - `gaps`: Receives missing module/include diagnostics and crate-name collisions.
pub(super) fn link(
    checkout: &Path,
    projects: &Map<String, Project>,
    files: &mut Files,
    gaps: &mut Vec<V>,
) {
    let by_path: Map<_, _> = files
        .iter()
        .filter(|(path, _)| path.ends_with(".rs"))
        .map(|(path, f)| (path.clone(), f.module.clone()))
        .collect();
    let by_module: Map<_, _> = by_path
        .iter()
        .map(|(path, module)| (module.clone(), path.clone()))
        .collect();
    let modules: BTreeSet<_> = by_path.values().cloned().collect();
    let is_bin_root_file = |f: &codalu_core::resolve::File| -> bool {
        let (_, m) = f.module.split_once("::").unwrap_or(("", &f.module));
        !f.is_test && m.starts_with("bin.") && m.matches('.').count() == 1
    };

    let mut mount_map: Map<String, Vec<Mount>> = Map::new();
    for (decl_path, decl) in files.iter().filter(|(path, _)| path.ends_with(".rs")) {
        let decl_project = decl.module.split_once("::").map_or("", |p| p.0);
        let decl_crate = crate_root(&decl.module, decl.is_test).to_owned();
        let decl_inline = inline_modules(&decl.facts);
        let bin_root = is_bin_root_file(decl);
        for (name, raw) in &decl.facts.imports {
            let Some(target) = module_path(checkout, decl_path, raw, decl.is_test, bin_root) else {
                continue;
            };
            if by_path.contains_key(&target) {
                let decl_scope = enclosing_mod(name, &decl_inline);
                mount_map.entry(target).or_default().push(Mount {
                    parent_module: join(&decl.module, decl_scope),
                    crate_root: decl_crate.clone(),
                    project: decl_project.to_owned(),
                });
            }
        }
    }
    let mount_info: Map<String, MountInfo> = mount_map
        .into_iter()
        .map(|(target, list)| {
            let first = list[0].clone();
            let unique = list.iter().all(|m| *m == first);
            (
                target,
                if unique {
                    MountInfo::Unique(first)
                } else {
                    MountInfo::Ambiguous
                },
            )
        })
        .collect();

    for (path, file) in files.iter_mut().filter(|(path, _)| path.ends_with(".rs")) {
        let f = Arc::make_mut(file);
        let (project, module) = f.module.split_once("::").unwrap_or(("", &f.module));
        let project = project.to_owned();
        let module = module.to_owned();
        let bin_root = !f.is_test && module.starts_with("bin.") && module.matches('.').count() == 1;
        let local = if let Some(MountInfo::Unique(m)) = mount_info.get(path.as_str())
            && m.project == project
        {
            m.crate_root.clone()
        } else {
            crate_root(&f.module, f.is_test).to_owned()
        };
        f.links.clear();
        f.links.insert("crate".into(), local.clone());

        let dir = Path::new(path).parent().unwrap_or(Path::new(""));
        let mut child_mods: Map<(String, String), String> = Map::new();
        for u in f.facts.units.iter().filter(|u| u.kind == "module") {
            let (scope, child) = u.name.rsplit_once('.').unwrap_or(("", &u.name));
            child_mods.insert(
                (scope.to_owned(), child.to_owned()),
                join(&f.module, &u.name),
            );
        }
        for (name, raw) in &f.facts.imports {
            let Some(target) = module_path(checkout, path, raw, f.is_test, bin_root) else {
                continue;
            };
            let Some(destination) = by_path.get(&target) else {
                gaps.push(json!({"path":path, "name":name,"destination":target,"cause":"Rust module path not indexed"}));
                // Sentinel prevents `resolve::relative` from falling back to `crate::<raw>`.
                f.links.insert(raw.clone(), "?".into());
                continue;
            };
            f.links.insert(raw.clone(), destination.clone());
            let (scope, child) = name.rsplit_once('.').unwrap_or(("", name.as_str()));
            child_mods.insert((scope.to_owned(), child.to_owned()), destination.clone());
            if scope.is_empty() {
                f.links.insert(child.to_owned(), destination.clone());
            }
        }
        for include in includes(&f.facts) {
            if indexed_path(checkout, dir, include).is_none_or(|p| !by_path.contains_key(&p)) {
                gaps.push(json!({"path":path,"destination":include,"cause":"included Rust source not indexed"}));
            }
        }

        // Resolve local child submodules (`use bar as b;` or inline `mod child { use child::f; }`).
        let inline_mods = inline_modules(&f.facts);
        let resolve_child = |mod_scope: &str, head: &str| -> Option<String> {
            if let Some(dest) = child_mods.get(&(mod_scope.to_owned(), head.to_owned())) {
                return Some(dest.clone());
            }
            let base = join(&f.module, mod_scope);
            let child = format!("{base}.{head}");
            modules.contains(&child).then_some(child)
        };
        let mut root_uses: BTreeSet<String> = BTreeSet::new();
        let mut inline_links: Map<String, BTreeSet<String>> = Map::new();
        let all_imports = f
            .facts
            .imports
            .iter()
            .map(|(n, r)| (n.as_str(), r.as_str()))
            .chain(
                f.facts
                    .alternatives
                    .iter()
                    .flat_map(|(n, rs)| rs.iter().map(move |r| (n.as_str(), r.as_str()))),
            );
        for (name, raw) in all_imports {
            if raw.starts_with('.') || raw.starts_with("@path/") || raw.starts_with("@inline/") {
                continue;
            }
            let (head, tail) = raw.split_once('.').unwrap_or((raw, ""));
            if head.is_empty() || matches!(head, "crate" | "std" | "core" | "alloc") {
                continue;
            }
            let mod_scope = enclosing_mod(name, &inline_mods);
            if mod_scope.is_empty() {
                root_uses.insert(raw.to_owned());
                if let Some(dest_mod) = resolve_child("", head)
                    && !f.links.contains_key(head)
                {
                    f.links.insert(head.to_owned(), dest_mod);
                }
            } else if let Some(dest_mod) = resolve_child(mod_scope, head) {
                inline_links
                    .entry(raw.to_owned())
                    .or_default()
                    .insert(join(&dest_mod, tail));
            }
        }
        for (raw, mut dests) in inline_links {
            if root_uses.contains(&raw) {
                let (head, tail) = raw.split_once('.').unwrap_or((raw.as_str(), ""));
                if let Some(root_dest) = f.links.get(head) {
                    dests.insert(join(root_dest, tail));
                } else {
                    dests.insert(join(&local, &raw));
                }
            }
            if dests.len() == 1 {
                let dest = dests.into_iter().next().unwrap();
                f.links.insert(raw, dest);
            } else {
                f.links.insert(raw.clone(), String::new());
                gaps.push(json!({"path":path,"name":raw,"cause":"ambiguous inline module import"}));
            }
        }

        // Resolve `super::` (`..`-prefixed) references inside `#[path]`-mounted files.
        match mount_info.get(path.as_str()) {
            Some(MountInfo::Unique(mount)) => {
                for raw_ref in super_refs(&f.facts) {
                    let levels = raw_ref.bytes().take_while(|&b| b == b'.').count();
                    if levels < 2 {
                        continue;
                    }
                    let linked = {
                        let tail = &raw_ref[levels..];
                        let mut cur_mod = mount.parent_module.as_str();
                        for _ in 0..(levels - 2) {
                            if let Some(parent_path) = by_module.get(cur_mod)
                                && let Some(MountInfo::Unique(parent_mount)) =
                                    mount_info.get(parent_path)
                            {
                                cur_mod = parent_mount.parent_module.as_str();
                            } else {
                                cur_mod = cur_mod.rsplit_once('.').map_or("", |p| p.0);
                            }
                        }
                        join(cur_mod, tail)
                    };
                    f.links.insert(raw_ref, linked);
                }
            }
            Some(MountInfo::Ambiguous) => {
                let refs = super_refs(&f.facts);
                if !refs.is_empty() {
                    for raw_ref in refs {
                        f.links.insert(raw_ref, String::new());
                    }
                    gaps.push(json!({"path":path,"cause":"ambiguous Rust module mount"}));
                }
            }
            None => {}
        }

        let Some(settings) = projects.get(&project) else {
            continue;
        };
        // In Rust, binaries (`src/main.rs` + its submodules, `src/bin/*`) and
        // integration tests (`tests/*.rs`) import their own package's `lib.rs`
        // by the package's crate name.
        let local_unprefixed = local.split_once("::").map_or(local.as_str(), |p| p.1);
        let is_binary_or_test =
            f.is_test || local_unprefixed == "binary" || local_unprefixed.starts_with("bin.");
        for name in settings
            .depends_on
            .iter()
            .chain(is_binary_or_test.then_some(&settings.name))
        {
            let root = format!("{name}::crate");
            if !modules.contains(&root) {
                continue;
            }
            let key = name.replace('-', "_");
            let existing = f.links.entry(key.clone()).or_insert_with(|| root.clone());
            if *existing != root {
                existing.clear();
                gaps.push(json!({"path":path,"name":key,"cause":"ambiguous crate import"}));
            }
        }
    }
}
