//! Link crate roots, module paths and literal code includes against one view.
//!
//! Rust can use the same file from several modules. A path selects the
//! indexed file, even when the importing project didn't declare the other
//! project as a Cargo dependency. No path here authorizes another file read.

use super::{Arc, BTreeSet, Files, Map, Path, V, json};
use crate::protocol::Project;
use codalu_core::{Facts, SiteKind, resolve::indexed_path};

/// List code includes whose filenames can affect the view's coverage gaps.
/// Text and byte includes can select arbitrary data outside our source index.
///
/// Args:
/// - `facts`: Syntax of one Rust source file.
///
/// Returns:
/// Paths passed to literal `include!` invocations, in source order.
pub(super) fn includes(facts: &Facts) -> impl Iterator<Item = &str> {
    facts
        .sites
        .iter()
        .filter(|s| {
            s.kind == SiteKind::Include && s.args.first().is_some_and(|arg| arg == "include")
        })
        .map(|s| s.expr.as_str())
}

/// Resolve the Rust adapter's import keys for an explicit `#[path]`.
/// Inside an inline module, a non-root file such as `api.rs` uses
/// `api/` as its base. Plain out-of-line declarations start beside the file.
///
/// Args:
/// - `root`: Absolute checkout directory.
/// - `path`: File declaring the module.
/// - `key`: Raw import destination supplied by the Rust adapter.
/// - `test`: Whether the file is under an integration-test root.
///
/// Returns:
/// The candidate checkout key, an empty string for a path outside the
/// checkout, or `None` for an ordinary import.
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

/// Give Rust files local and external crate roots without inspecting a Cargo
/// manifest. A binary next to a library and each integration test have
/// their own `crate::` root. The import name of a project is its name
/// with hyphens replaced by underscores.
///
/// Args:
/// - `checkout`: Absolute checkout root used to normalize literal include paths.
/// - `projects`: Named import namespaces and their dependencies.
/// - `files`: Files whose modules already include their project prefix.
/// - `gaps`: Receives missing code paths and collisions between crate names.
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
