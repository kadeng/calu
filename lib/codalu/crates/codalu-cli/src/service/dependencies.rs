//! Read Python declarations for imports the checkout doesn't supply.
//!
//! A stub can tell us the contract of a base class even when the package
//! isn't part of the review. Dependencies live under synthetic `@deps/`
//! paths. Their declarations participate in lookup, but their uses don't
//! become review sites. The worker reads source and never imports it.

use super::{Arc, File, Files, Map, Path, PathBuf, Pool, Result, V, json, parse};
use codalu_core::{SiteKind, resolve::relative};
use std::collections::BTreeSet;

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

/// Provide the declarations needed by the project's imports. An overlay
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
        let mut seen = files
            .values()
            .map(|f| f.module.clone())
            .collect::<BTreeSet<_>>();
        let mut queue = files
            .iter()
            .filter(|(p, _)| python_file(p))
            .flat_map(|(p, f)| imports(p, f))
            .collect::<BTreeSet<_>>();
        let mut count = 0;
        while let Some(name) = queue.pop_first() {
            if !seen.insert(name.clone())
                || name
                    .split('.')
                    .any(|n| n.is_empty() || !n.chars().all(|c| c.is_alphanumeric() || c == '_'))
            {
                continue;
            }
            if let Some((prefix, _)) = name.rsplit_once('.') {
                queue.insert(prefix.into());
            }
            let found = match cached.remove(&name) {
                Some(pair) => Some(pair),
                None => match python_source(&roots, &name, pool) {
                    Ok(pair) => pair,
                    Err(e) => {
                        gaps.push(json!({"path":format!("@deps/{name}"),"cause":e.to_string()}));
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
                    break;
                }
                queue.extend(imports(&path, &f));
                files.insert(path, f);
            }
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
            if modules.contains(name.as_str())
                || modules.contains(parent)
                || matches!(parent, "typing" | "typing_extensions" | "collections.abc")
                || matches!(name.as_str(), "typing" | "typing_extensions" | "__future__")
                || parent == "__future__"
            {
                continue;
            }
            gaps.push(json!({"path":path,"cause":"missing dependency declaration","name":name}));
        }
    }
    Ok(())
}
