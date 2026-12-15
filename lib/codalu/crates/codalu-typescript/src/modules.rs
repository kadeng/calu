//! Resolve JS and TS specifiers against the current view. Oxc sees the
//! in-memory file names, including unsaved buffers, and never opens a project.
use codalu_core::{join, resolve::File};
use oxc_resolver::{FileMetadata, FileSystem, ResolveError, ResolveOptions, ResolverGeneric};
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    io,
    path::{Path, PathBuf},
};

#[derive(Default)]
struct Paths(Map<PathBuf, FileMetadata>);

impl FileSystem for Paths {
    fn new() -> Self {
        Self::default()
    }
    fn read(&self, _: &Path) -> io::Result<Vec<u8>> {
        Err(io::ErrorKind::NotFound.into())
    }
    fn read_to_string(&self, _: &Path) -> io::Result<String> {
        Err(io::ErrorKind::NotFound.into())
    }
    fn metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.0
            .get(path)
            .copied()
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    fn symlink_metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.metadata(path)
    }
    fn read_link(&self, _: &Path) -> Result<PathBuf, ResolveError> {
        Err(io::Error::from(io::ErrorKind::NotFound).into())
    }
    fn canonicalize(&self, path: &Path) -> io::Result<PathBuf> {
        self.metadata(path).map(|_| path.to_owned())
    }
}

fn strings(values: &[&str]) -> Vec<String> {
    values.iter().map(|s| s.to_string()).collect()
}

/// Link one view. A barrel inherits only names the source module exported.
/// Two star exports with different destinations leave the name ambiguous.
pub fn link_modules(files: &mut Map<String, File>) {
    if !files.values().any(|f| !f.facts.specifiers.is_empty()) {
        return;
    }
    let mut paths = Paths::default();
    let mut modules = Map::new();
    let mut exports = Map::new();
    for (path, file) in files.iter() {
        if !crate::handles(Path::new(path)) {
            continue;
        }
        let full = Path::new("/").join(path);
        for dir in full.ancestors().skip(1) {
            paths
                .0
                .insert(dir.into(), FileMetadata::new(false, true, false));
        }
        paths
            .0
            .insert(full.clone(), FileMetadata::new(true, false, false));
        modules.insert(full.clone(), file.module.clone());
        exports.insert(file.module.clone(), file.facts.exports.clone());
    }
    let resolver = ResolverGeneric::new_with_file_system(
        paths,
        ResolveOptions {
            symlinks: false,
            extensions: strings(&[
                ".ts", ".tsx", ".mts", ".cts", ".d.ts", ".js", ".jsx", ".mjs", ".cjs",
            ]),
            extension_alias: vec![
                (
                    ".js".into(),
                    strings(&[".ts", ".tsx", ".d.ts", ".js", ".jsx"]),
                ),
                (".mjs".into(), strings(&[".mts", ".d.mts", ".mjs"])),
                (".cjs".into(), strings(&[".cts", ".d.cts", ".cjs"])),
                (".jsx".into(), strings(&[".tsx", ".jsx"])),
            ],
            ..Default::default()
        },
    );
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty() {
            continue;
        }
        file.links.clear();
        file.star_exports.clear();
        let full = Path::new("/").join(path);
        let dir = full.parent().unwrap_or(Path::new("/"));
        for (raw, (source, name)) in &file.facts.specifiers {
            let target = resolver
                .resolve(dir, source)
                .ok()
                .and_then(|r| modules.get(r.path()))
                .map_or_else(|| source.replace('/', "."), Clone::clone);
            file.links.insert(raw.clone(), join(&target, name));
        }
    }
    let mut changed = true;
    while changed {
        changed = false;
        for file in files
            .values_mut()
            .filter(|f| !f.facts.export_all.is_empty())
        {
            for raw in &file.facts.export_all {
                let Some(target) = file.links.get(raw) else {
                    continue;
                };
                let Some(inherited) = exports.get(target) else {
                    continue;
                };
                let names = inherited
                    .difference(&file.facts.exports)
                    .filter(|n| *n != "default")
                    .cloned()
                    .collect::<Set<_>>();
                for n in names {
                    let dest = join(target, &n);
                    let binding = file
                        .star_exports
                        .entry(n.clone())
                        .or_insert_with(|| dest.clone());
                    if *binding != dest {
                        binding.clear();
                    }
                    changed |= exports.entry(file.module.clone()).or_default().insert(n);
                }
            }
        }
    }
}
