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
use codalu_core::{Facts, SiteKind, resolve::indexed_path};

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

/// Resolve a synthetic `#[path = "..."]` import key emitted by `codalu-rust`
/// into a normalized checkout-relative path without touching disk.
///
/// `codalu-rust` tags out-of-line module attributes with `@path/<lit>` (resolved
/// relative to `path`'s directory) and attributes inside inline `mod foo { ... }`
/// blocks with `@inline/<mod_path>/<lit>`. Matching rustc's module-file rules,
/// inline modules inside non-root files such as `src/api.rs` resolve relative to
/// `src/api/`, whereas crate roots (`lib.rs`, `main.rs`), `mod.rs`, and
/// integration-test roots (`test == true`, which are each their own crate root)
/// resolve directly from the file's own directory.
///
/// Args:
/// - `root`: Canonical checkout root directory.
/// - `path`: Checkout-relative path of the file declaring the module.
/// - `key`: Raw import destination from `File.facts.imports`.
/// - `test`: `true` when `path` belongs to a test root (an integration-test crate).
///
/// Returns:
/// `Some(checkout_key)` for `@path/` and `@inline/` keys (or `Some("")` when
/// the path escapes `root`), or `None` for ordinary non-`#[path]` imports.
fn module_path(root: &Path, path: &str, key: &str, test: bool) -> Option<String> {
    let file = Path::new(path);
    let mut directory = file.parent()?.to_path_buf();
    let literal = if let Some(raw) = key.strip_prefix("@path/") {
        raw
    } else {
        let raw = key.strip_prefix("@inline/")?;
        if !test && !matches!(file.file_name()?.to_str()?, "main.rs" | "mod.rs" | "lib.rs") {
            directory.push(file.file_stem()?);
        }
        raw
    };
    Some(indexed_path(root, &directory, literal).unwrap_or_default())
}

/// Populate `File::links` and report Rust-specific coverage gaps for every
/// `.rs` file in `files` without reading `Cargo.toml`.
///
/// For each Rust file, clears prior links and wires up:
/// 1. `"crate"` to the file's local crate root (each integration-test file is
///    its own crate root; a `main.rs` next to `lib.rs` uses its `"binary"` root).
/// 2. Explicit `#[path = "..."]` declarations (`@path/` and `@inline/`),
///    binding both the raw key and bare module name to the target module, or
///    recording a `"Rust module path not indexed"` gap and binding `"?"` so
///    later lookup does not misresolve it under `crate::`.
/// 3. Literal `include!` checks, recording `"included Rust source not indexed"`
///    when the target is outside the checkout or absent from `files`.
/// 4. Local child submodules (`use child::item` inside `crate.parent` binds
///    `child` to `crate.parent.child` when that submodule exists and no explicit
///    `#[path]` link already owns `child`).
/// 5. External crate imports from `projects[project].depends_on` — plus the
///    project's own library crate for `binary` (`main.rs`) and integration-test
///    files — normalizing hyphens to underscores (`my-crate` -> `my_crate`).
///    Collisions between distinct targets clear the link and emit an
///    `"ambiguous crate import"` gap.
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
    let modules: BTreeSet<_> = files
        .iter()
        .filter(|(path, _)| path.ends_with(".rs"))
        .map(|(_, f)| f.module.clone())
        .collect();
    for (path, file) in files.iter_mut().filter(|(path, _)| path.ends_with(".rs")) {
        let f = Arc::make_mut(file);
        let (project, module) = f.module.split_once("::").unwrap_or(("", &f.module));
        let local = if f.is_test {
            f.module.as_str()
        } else {
            f.module.split('.').next().unwrap()
        };
        f.links.clear();
        f.links.insert("crate".into(), local.to_owned());
        let dir = Path::new(path).parent().unwrap_or(Path::new(""));
        for (name, raw) in &f.facts.imports {
            let Some(target) = module_path(checkout, path, raw, f.is_test) else {
                continue;
            };
            let Some(destination) = by_path.get(&target) else {
                gaps.push(json!({"path":path, "name":name,"destination":target,"cause":"Rust module path not indexed"}));
                // Sentinel prevents `resolve::relative` from falling back to `crate::<raw>`.
                f.links.insert(raw.clone(), "?".into());
                continue;
            };
            f.links.insert(raw.clone(), destination.clone());
            if !name.contains('.') {
                f.links.insert(name.clone(), destination.clone());
            }
        }
        for include in includes(&f.facts) {
            if indexed_path(checkout, dir, include).is_none_or(|p| !by_path.contains_key(&p)) {
                gaps.push(json!({"path":path,"destination":include,"cause":"included Rust source not indexed"}));
            }
        }
        // Within a nested module, `use child::save` can name a file
        // immediately below it. Prefer that path to a root-level module.
        for raw in f
            .facts
            .imports
            .values()
            .chain(f.facts.alternatives.values().flatten())
        {
            let Some((head, _)) = raw.split_once('.') else {
                continue;
            };
            if head.is_empty() || matches!(head, "crate" | "std" | "core" | "alloc") {
                continue;
            }
            let child = format!("{}.{head}", f.module);
            if !f.links.contains_key(head) && modules.contains(&child) {
                f.links.insert(head.to_owned(), child);
            }
        }
        let Some(settings) = projects.get(project) else {
            continue;
        };
        // In Rust, a binary (`src/main.rs`) and integration tests (`tests/*.rs`)
        // import their own package's `lib.rs` by the package's crate name.
        for name in settings
            .depends_on
            .iter()
            .chain((module == "binary" || f.is_test).then_some(&settings.name))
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
