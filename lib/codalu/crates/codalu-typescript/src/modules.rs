//! Snapshot-isolated ECMAScript and TypeScript module resolution.
//!
//! Codalu compares two snapshots (such as a committed tree and an overlay with
//! unsaved edits or deletions). Letting `oxc_resolver` read the real checkout
//! would leak deleted or unindexed files into resolution. Instead, [`Paths`]
//! feeds Oxc a purely in-memory virtual filesystem containing only the indexed
//! JS/TS paths, their synthetic parent directories, and any retained
//! `tsconfig.json` files (`Facts::raw_config`) present in the snapshot.
//! `package.json`, `node_modules`, symlinks, and host files are never read.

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

/// Purely in-memory [`FileSystem`] for `oxc_resolver` built from one snapshot.
///
/// Answers existence/directory probes from `meta` and serves raw file contents
/// only for retained resolver configs (such as `tsconfig.json`) stored in
/// `configs`. All other paths, symlinks, and host files return `NotFound`.
#[derive(Default)]
struct Paths {
    /// Synthetic file and ancestor-directory metadata for indexed snapshot paths.
    meta: Map<PathBuf, FileMetadata>,
    /// Raw text of snapshot config files (`Facts::raw_config`, e.g. `tsconfig.json`).
    configs: Map<PathBuf, String>,
}

impl FileSystem for Paths {
    /// Create an empty synthetic filesystem with no access to the host disk.
    ///
    /// Returns:
    /// An empty [`Paths`] table.
    fn new() -> Self {
        Self::default()
    }
    /// Return the bytes of a retained snapshot config file (such as `tsconfig.json`),
    /// or `NotFound` for source files, `package.json`, and anything outside this view.
    ///
    /// Args:
    /// - `path`: Absolute path under the synthetic root.
    ///
    /// Returns:
    /// UTF-8 bytes of the retained config file, or `io::ErrorKind::NotFound`.
    fn read(&self, path: &Path) -> io::Result<Vec<u8>> {
        self.configs
            .get(path)
            .map(|text| text.as_bytes().to_vec())
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Return the text of a retained snapshot config file (such as `tsconfig.json`),
    /// or `NotFound` for source files, `package.json`, and anything outside this view.
    ///
    /// Args:
    /// - `path`: Absolute path under the synthetic root.
    ///
    /// Returns:
    /// Text of the retained config file, or `io::ErrorKind::NotFound`.
    fn read_to_string(&self, path: &Path) -> io::Result<String> {
        self.configs
            .get(path)
            .cloned()
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Answer file and directory existence probes strictly from this snapshot.
    ///
    /// Args:
    /// - `path`: Absolute path under the synthetic root.
    ///
    /// Returns:
    /// Stored [`FileMetadata`], or `io::ErrorKind::NotFound` if absent from the view.
    fn metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.meta
            .get(path)
            .copied()
            .ok_or_else(|| io::ErrorKind::NotFound.into())
    }
    /// Match [`Self::metadata`] because the synthetic view models no symlinks.
    ///
    /// Args:
    /// - `path`: Absolute path under the synthetic root.
    ///
    /// Returns:
    /// Same metadata or `NotFound` error as [`Self::metadata`].
    fn symlink_metadata(&self, path: &Path) -> io::Result<FileMetadata> {
        self.metadata(path)
    }
    /// Refuse all symlink resolution without touching the host filesystem.
    ///
    /// Args:
    /// - `_path`: Requested symlink path, ignored.
    ///
    /// Returns:
    /// Always `Err(ResolveError)` wrapping `io::ErrorKind::NotFound`.
    fn read_link(&self, _path: &Path) -> Result<PathBuf, ResolveError> {
        Err(io::Error::from(io::ErrorKind::NotFound).into())
    }
    /// Validate that `path` exists in the synthetic tree without consulting the
    /// host OS or normalizing through host symlinks.
    ///
    /// Args:
    /// - `path`: Candidate absolute path produced by Oxc.
    ///
    /// Returns:
    /// Owned copy of `path` if present in `meta`, otherwise `io::ErrorKind::NotFound`.
    fn canonicalize(&self, path: &Path) -> io::Result<PathBuf> {
        self.metadata(path).map(|_| path.to_owned())
    }
}

/// Convert a static slice of extension strings into owned `Vec<String>` in the
/// same priority order for [`ResolveOptions`].
///
/// Args:
/// - `values`: Extension suffixes in resolution priority order.
///
/// Returns:
/// Owned copies preserving the order of `values`.
fn strings(values: &[&str]) -> Vec<String> {
    values.iter().map(|s| s.to_string()).collect()
}

/// Construct Oxc [`ResolveOptions`] shared by the tsconfig-enabled pass and
/// the plain fallback pass.
///
/// Prefers TypeScript source files over emitted JavaScript files both in bare
/// extension search order and via `extension_alias` (so ESM imports written as
/// `./store.js`, `./mod.mjs`, `./mod.cjs`, or `./app.jsx` resolve to `.ts`/`.tsx`/`.mts`/`.cts`
/// source files first). Disables symlinks so resolution stays inside [`Paths`].
///
/// Args:
/// - `use_tsconfig`: If `true`, enables `TsconfigDiscovery::Auto` over retained
///   `tsconfig.json` files in [`Paths::configs`]; if `false`, disables tsconfig
///   loading (used as a fallback when a tsconfig is malformed).
///
/// Returns:
/// Configured [`ResolveOptions`] for `oxc_resolver`.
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

/// Register a virtual file and every synthetic ancestor directory in `meta`.
///
/// Args:
/// - `meta`: Synthetic metadata table to populate.
/// - `full`: Absolute path under the synthetic root.
fn insert_path(meta: &mut Map<PathBuf, FileMetadata>, full: &Path) {
    for dir in full.ancestors().skip(1) {
        meta.insert(dir.into(), FileMetadata::new(false, true, false));
    }
    meta.insert(full.to_path_buf(), FileMetadata::new(true, false, false));
}

/// Resolve all JS/TS module specifiers and transitive `export *` re-exports
/// against the exact files and retained `tsconfig.json` configs in `files`.
///
/// Updates each file's `links` and `star_exports` in place (via `Arc::make_mut`
/// for files with specifiers or `export_all`):
/// - Returns immediately with no gaps if no file in `files` has any recorded
///   specifiers (note: an unused malformed `tsconfig.json` is therefore only
///   diagnosed when a file with specifiers triggers tsconfig discovery).
/// - Uses TypeScript-first extension priority and `extension_alias` so imports
///   like `./store.js` resolve to `store.ts`.
/// - If loading a snapshot `tsconfig.json` fails, records one `"invalid tsconfig"`
///   gap for that config path and retries the failing specifier with a lazy
///   plain resolver (`use_tsconfig = false`).
/// - Specifiers that do not resolve to a file in the view (such as third-party
///   packages or missing targets) fall back to `source.replace('/', ".")`.
/// - Propagates `export *` across barrel chains to a fixed point. Explicit
///   exports override wildcard names, `"default"` is never forwarded by
///   `export *` (per ECMAScript semantics), and conflicting wildcard sources
///   clear the entry to `""` to mark it ambiguous.
/// - Validates relative (`./` or `../`) re-exports after wildcard propagation:
///   if the target module is absent or lacks the re-exported name, clears the
///   link and records a gap. Non-relative re-exports (packages or tsconfig path
///   aliases) are not checked for unresolved re-export gaps here.
///
/// Args:
/// - `files`: Complete snapshot file map updated with resolved `links` and `star_exports`.
///
/// Returns:
/// `(path, diagnostic)` pairs for each invalid `tsconfig.json`, unresolved
/// relative re-export, and ambiguous wildcard re-export encountered.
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
