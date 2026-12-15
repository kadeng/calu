//! Resolve declarations from the explicitly supplied search roots. Never import
//! a package or add its source files to the project's set of reviewable callers.
use super::{File, Map, Path, PathBuf, Pool, Result, V, json, parse};
use codalu_core::resolve::relative;
use std::collections::BTreeSet;

/// Use the import sites, since 'import a.b' binds a but needs a.b on disk.
fn imports<'a>(path: &'a str, file: &'a File) -> impl Iterator<Item = String> + 'a {
    file.facts
        .sites
        .iter()
        .filter(|s| matches!(s.kind, "import" | "alias"))
        .map(|s| relative(file, path, &s.expr))
}

/// Prefer stubs within each root. A missing file may be an imported symbol,
/// so the caller also tries its parent module.
fn python_source(
    roots: &[PathBuf],
    name: &str,
    pool: &Pool,
) -> std::io::Result<Option<(String, File)>> {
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
            file.module = name.to_owned();
            return Ok(Some((path, file)));
        }
    }
    Ok(None)
}

/// Recompute reachability after overlay edits. Keep declarations already
/// present in the base snapshot and consult the roots for new imports only.
pub(super) fn python(
    files: &mut Map<String, File>,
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
