//! Resolve ECMAScript imports against one snapshot.
//!
//! If an overlay deletes a source file, a resolver that reads the checkout
//! could still find it. Give Oxc only the indexed paths and their parent
//! directories so its answers depend on the selected view.

use codalu_core::{join, resolve::Files};
use oxc_resolver::{
    FileMetadata, FileSystem, ResolveError, ResolveOptions, ResolverGeneric, TsconfigDiscovery,
};
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    io,
    path::{Path, PathBuf},
    sync::Arc,
};

/// An in-memory directory tree that answers existence checks and serves only
/// retained resolver configuration files such as `tsconfig.json`.
#[derive(Default)]
struct Paths {
    meta: Map<PathBuf, FileMetadata>,
    configs: Map<PathBuf, String>,
}

impl FileSystem for Paths {
    /// Create the resolver's isolated filesystem.
    ///
    /// Returns:
    /// Empty metadata and config tables with no access to the host filesystem.
    fn new() -> Self {
        Self::default()
    }
    /// Serve retained `tsconfig.json` bytes from this snapshot while preventing
    /// reads of host files or unindexed package metadata.
    ///
    /// Args:
    /// - `path`: Absolute path inside the synthetic root.
    ///
    /// Returns:
    /// Snapshot bytes for a retained config file, or `NotFound` for any other path.
    fn read(&self, path: &Path) -> io::Result<Vec<u8>> {
        self.configs
            .get(path)
            .map(|text| text.as_bytes().to_vec())
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Serve retained `tsconfig.json` text from this snapshot while keeping
    /// `package.json` and other files outside this virtual tree.
    ///
    /// Args:
    /// - `path`: Absolute path inside the synthetic root.
    ///
    /// Returns:
    /// Snapshot text for a retained config file, or `NotFound` for any other path.
    fn read_to_string(&self, path: &Path) -> io::Result<String> {
        self.configs
            .get(path)
            .cloned()
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Answer file and directory probes using only this view.
    ///
    /// Args:
    /// - `path`: Absolute path inside the synthetic root.
    ///
    /// Returns:
    /// Stored metadata or `NotFound` if the view has no such path.
    fn metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.meta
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

/// Build Oxc resolver options shared between tsconfig-aware and fallback passes.
///
/// Args:
/// - `use_tsconfig`: Whether to discover snapshot `tsconfig.json` files automatically.
///
/// Returns:
/// Resolver options preferring TypeScript source over emitted JavaScript extensions.
fn resolve_options(use_tsconfig: bool) -> ResolveOptions {
    ResolveOptions {
        symlinks: false,
        tsconfig: use_tsconfig.then_some(TsconfigDiscovery::Auto),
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
    }
}

/// Insert a virtual file and its parent directories into the snapshot metadata tree.
///
/// Args:
/// - `meta`: Synthetic metadata table to populate.
/// - `full`: Absolute path inside the synthetic root.
fn insert_path(meta: &mut Map<PathBuf, FileMetadata>, full: &Path) {
    for dir in full.ancestors().skip(1) {
        meta.insert(dir.into(), FileMetadata::new(false, true, false));
    }
    meta.insert(full.to_path_buf(), FileMetadata::new(true, false, false));
}

/// Resolve module specifiers and wildcard re-exports against exactly the
/// paths and `tsconfig.json` files in the view. Prefer TypeScript source for
/// emitted JavaScript extensions. Explicit exports override wildcard names.
/// A wildcard doesn't forward `default`, and conflicting destinations stay ambiguous.
///
/// Unresolved imports keep an external spelling. A relative re-export
/// that points to a private or missing name cannot prove a binding.
/// A malformed `tsconfig.json` reports a gap and falls back to plain resolution.
///
/// Args:
/// - `files`: Complete file map to update with per-view links and inherited exports.
///
/// Returns:
/// A path and diagnostic for each invalid tsconfig, unresolved relative re-export or ambiguous wildcard.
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
        let full = root.join(path);
        if crate::handles(Path::new(path)) {
            insert_path(&mut paths.meta, &full);
            modules.insert(full, file.module.clone());
            exports.insert(file.module.clone(), file.facts.exports.clone());
        } else if let Some(raw) = &file.facts.raw_config {
            insert_path(&mut paths.meta, &full);
            paths.configs.insert(full, raw.clone());
        }
    }
    let has_tsconfig = !paths.configs.is_empty();
    let fallback_meta = has_tsconfig.then(|| paths.meta.clone());
    let resolver = ResolverGeneric::new_with_file_system(paths, resolve_options(has_tsconfig));
    let mut fallback: Option<ResolverGeneric<Paths>> = None;
    let mut bad_configs = Set::new();
    let mut gaps = vec![];
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty() {
            continue;
        }
        let file = Arc::make_mut(file);
        file.links.clear();
        file.star_exports.clear();
        let full = root.join(path);
        for (raw, (source, name)) in &file.facts.specifiers {
            let resolved = match resolver.resolve_file(&full, source) {
                Ok(res) => Ok(res),
                Err(ResolveError::TsconfigLoadFailed { path: cfg, .. }) => {
                    let rel = cfg
                        .strip_prefix(root)
                        .unwrap_or(&cfg)
                        .to_string_lossy()
                        .replace('\\', "/");
                    if bad_configs.insert(rel.clone()) {
                        gaps.push((rel, "invalid tsconfig".into()));
                    }
                    let plain = fallback.get_or_insert_with(|| {
                        ResolverGeneric::new_with_file_system(
                            Paths {
                                meta: fallback_meta.clone().unwrap_or_default(),
                                configs: Map::new(),
                            },
                            resolve_options(false),
                        )
                    });
                    plain.resolve_file(&full, source)
                }
                Err(err) => Err(err),
            };
            let target = resolved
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
