//! Resolve ECMAScript imports against one snapshot.
//!
//! If an overlay deletes a source file, a resolver that reads the checkout
//! could still find it. Give Oxc only the indexed paths and their parent
//! directories so its answers depend on the selected view.

use codalu_core::{join, resolve::Files};
use oxc_resolver::{FileMetadata, FileSystem, ResolveError, ResolveOptions, ResolverGeneric};
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    io,
    path::{Path, PathBuf},
    sync::Arc,
};

/// An in-memory directory tree that answers existence checks but exposes no file contents.
#[derive(Default)]
struct Paths(Map<PathBuf, FileMetadata>);

impl FileSystem for Paths {
    /// Create the resolver's isolated filesystem.
    ///
    /// Returns:
    /// An empty metadata table with no access to the host filesystem.
    fn new() -> Self {
        Self::default()
    }
    /// Prevent the resolver from reading files outside the snapshot or
    /// consulting unindexed package metadata.
    ///
    /// Args:
    /// - `_path`: Requested filename, ignored even for a known entry.
    ///
    /// Returns:
    /// A `NotFound` I/O error for every byte-content request.
    fn read(&self, _path: &Path) -> io::Result<Vec<u8>> {
        Err(io::ErrorKind::NotFound.into())
    }
    /// Keep text files such as `package.json` outside this metadata-only model.
    ///
    /// Args:
    /// - `_path`: Requested filename, ignored.
    ///
    /// Returns:
    /// A `NotFound` I/O error for every text request.
    fn read_to_string(&self, _path: &Path) -> io::Result<String> {
        Err(io::ErrorKind::NotFound.into())
    }
    /// Answer file and directory probes using only this view.
    ///
    /// Args:
    /// - `path`: Absolute path inside the synthetic root.
    ///
    /// Returns:
    /// Stored metadata or `NotFound` if the view has no such path.
    fn metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.0
            .get(path)
            .copied()
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Make link-aware probes agree with ordinary lookup because this view has no symlinks.
    ///
    /// Args:
    /// - `path`: Absolute path inside the synthetic root.
    ///
    /// Returns:
    /// The same metadata or missing-path error as `metadata`.
    fn symlink_metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.metadata(path)
    }
    /// Decline all link traversal without consulting the host filesystem.
    ///
    /// Args:
    /// - `_path`: Requested link path, ignored.
    ///
    /// Returns:
    /// A `NotFound` resolver error for every request.
    fn read_link(&self, _path: &Path) -> Result<PathBuf, ResolveError> {
        Err(io::Error::from(io::ErrorKind::NotFound).into())
    }
    /// Keep resolution in the virtual root and require an indexed path.
    ///
    /// Args:
    /// - `path`: Absolute candidate path from the resolver.
    ///
    /// Returns:
    /// The same path if present, or `NotFound` if absent.
    fn canonicalize(&self, path: &Path) -> io::Result<PathBuf> {
        self.metadata(path).map(|_| path.to_owned())
    }
}

/// Supply the owned extension lists required by the resolver without changing priority.
///
/// Args:
/// - `values`: Suffixes in search order.
///
/// Returns:
/// Owned copies in the same order.
fn strings(values: &[&str]) -> Vec<String> {
    values.iter().map(|s| s.to_string()).collect()
}

/// Resolve module specifiers and wildcard re-exports against exactly the
/// paths in the view. Prefer TypeScript source for emitted JavaScript
/// extensions. Explicit exports override wildcard names. A wildcard
/// doesn't forward `default`, and conflicting destinations stay ambiguous.
///
/// Unresolved imports keep an external spelling. A relative re-export
/// that points to a private or missing name cannot prove a binding.
/// No package metadata or TypeScript configuration is read and the
/// shared syntax remains unchanged.
///
/// Args:
/// - `files`: Complete file map to update with per-view links and inherited exports.
///
/// Returns:
/// A path and diagnostic for each unresolved relative re-export or ambiguous wildcard.
pub fn link_modules(files: &mut Files) -> Vec<(String, String)> {
    if !files.values().any(|f| !f.facts.specifiers.is_empty()) {
        return vec![];
    }
    // Oxc expects absolute paths, even in a synthetic filesystem.
    let root = Path::new(if cfg!(windows) { "C:/" } else { "/" });
    let mut paths = Paths::default();
    let mut modules = Map::new();
    let mut exports = Map::new();
    for (path, file) in files.iter() {
        if !crate::handles(Path::new(path)) {
            continue;
        }
        let full = root.join(path);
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
        let file = Arc::make_mut(file);
        file.links.clear();
        file.star_exports.clear();
        let full = root.join(path);
        let dir = full.parent().unwrap_or(root);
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
            let file = Arc::make_mut(file);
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
    // Wait for the transitive wildcard names before checking named exports.
    // A barrel can forward a name it got through another barrel.
    let mut gaps = vec![];
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty() {
            continue;
        }
        let file = Arc::make_mut(file);
        let mut public = Set::new();
        for exported in &file.facts.exports {
            for local in std::iter::once(exported)
                .chain(file.facts.value_aliases.get(exported).into_iter().flatten())
            {
                if let Some(raw) = file.facts.imports.get(local) {
                    public.insert(raw);
                }
            }
        }
        public.extend(&file.facts.export_all);
        for raw in public {
            let Some((source, name)) = file.facts.specifiers.get(raw) else {
                continue;
            };
            if !source.starts_with('.') {
                continue;
            }
            let Some(dest) = file.links.get_mut(raw) else {
                continue;
            };
            let module = if name.is_empty() {
                dest.as_str()
            } else {
                dest.rsplit_once('.').map_or("", |p| p.0)
            };
            if !exports
                .get(module)
                .is_some_and(|names| name.is_empty() || names.contains(name))
            {
                gaps.push((path.clone(), format!("unresolved relative re-export {raw}")));
                dest.clear();
            }
        }
        for (name, dest) in &file.star_exports {
            if dest.is_empty() {
                gaps.push((path.clone(), format!("ambiguous wildcard re-export {name}")));
            }
        }
    }
    gaps
}
