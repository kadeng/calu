//! Snapshot-isolated ECMAScript and TypeScript module resolution.
//!
//! Codalu compares two snapshots (such as a committed tree and an overlay with
//! unsaved edits or deletions). Letting `oxc_resolver` read the real checkout
//! would leak deleted or unindexed files into resolution. Instead, [`Paths`]
//! feeds Oxc a purely in-memory virtual filesystem containing only the indexed
//! JS/TS paths, their synthetic parent directories, and any retained
//! `tsconfig.json` files (`Facts::raw_config`) present in the snapshot.
//! `package.json`, `node_modules`, symlinks, and host files are never read.

use crate::extract::{CJS_EXPORT_MARKER, REEXPORT_PREFIX};
use codalu_core::{join, resolve::Files};
use oxc_resolver::{
    FileMetadata, FileSystem, ResolveError, ResolveOptions, ResolverGeneric, TsConfig,
    TsconfigDiscovery,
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

/// Canonical origin state for one `(module, exported_name)` pair across
/// re-export and `export *` propagation.
///
/// The lattice `Absent -> Unique(id) -> Ambiguous` is finite of height 2, so
/// wildcard barrel cycles (`a <-> b`) and diamond `export *` graphs converge cleanly:
/// two barrels exporting the same canonical target retain `Unique(id)`, whereas
/// conflicting targets transition to `Ambiguous`.
#[derive(Clone, PartialEq, Eq)]
enum Origin {
    /// Unambiguous canonical definition (`module.symbol` or namespace `module`).
    Unique(String),
    /// Multiple distinct canonical origins collide under the same exported name.
    Ambiguous,
}

/// Check whether a config path is an entry-point `tsconfig` / `jsconfig` file rather
/// than an ordinary JSON config retained only as a potential `extends` target.
///
/// Args:
/// - `path`: Synthetic or checkout-relative config path.
///
/// Returns:
/// `true` for filenames matching `tsconfig*.json`, `jsconfig*.json`, or `*.tsconfig.json`.
fn is_tsconfig_entry(path: &Path) -> bool {
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
    (name.starts_with("tsconfig")
        || name.starts_with("jsconfig")
        || name.ends_with(".tsconfig.json"))
        && name.ends_with(".json")
}

/// Strip the synthetic virtual root from `cfg` and normalize path separators
/// for diagnostic gap reporting.
///
/// Args:
/// - `root`: Synthetic root prefix (`/` on Unix, `C:/` on Windows).
/// - `cfg`: Absolute path inside the synthetic filesystem.
///
/// Returns:
/// Checkout-relative forward-slash path string.
fn rel_path(root: &Path, cfg: &Path) -> String {
    cfg.strip_prefix(root)
        .unwrap_or(cfg)
        .to_string_lossy()
        .replace('\\', "/")
}

/// Record at most one tsconfig diagnostic gap per config file path.
///
/// Args:
/// - `root`: Synthetic root prefix (`/` on Unix, `C:/` on Windows).
/// - `bad_configs`: Set of config paths already reported in `gaps`.
/// - `gaps`: Accumulated `(path, cause)` diagnostics for the view.
/// - `cfg`: Absolute path of the offending tsconfig file.
/// - `cause`: Human-readable diagnostic message.
fn record_config_gap(
    root: &Path,
    bad_configs: &mut Set<String>,
    gaps: &mut Vec<(String, String)>,
    cfg: &Path,
    cause: String,
) {
    let rel = rel_path(root, cfg);
    if bad_configs.insert(rel.clone()) {
        gaps.push((rel, cause));
    }
}

/// Collect diagnostics attached to an already-loaded `tsconfig` (including
/// broken `extends` bases and invalid `references`) into `gaps`.
///
/// Args:
/// - `root`: Synthetic root prefix (`/` on Unix, `C:/` on Windows).
/// - `bad_configs`: Set of config paths already reported in `gaps`.
/// - `gaps`: Accumulated `(path, cause)` diagnostics for the view.
/// - `tc`: Loaded [`TsConfig`] returned by `oxc_resolver`.
fn collect_tsconfig_diagnostics(
    root: &Path,
    bad_configs: &mut Set<String>,
    gaps: &mut Vec<(String, String)>,
    tc: &TsConfig,
) {
    for diag in tc.diagnostics() {
        record_config_gap(
            root,
            bad_configs,
            gaps,
            &diag.path,
            format!("invalid tsconfig: {}", diag.error),
        );
    }
}

/// Merge a propagated [`Origin`] into `origins[(module, name)]` under the
/// `Absent -> Unique -> Ambiguous` lattice.
///
/// Args:
/// - `origins`: Canonical origin map keyed by `(module, exported_name)`.
/// - `module`: Module receiving or re-exporting `name`.
/// - `name`: Exported identifier in `module`.
/// - `incoming`: Propagated canonical origin from a target module.
/// - `changed`: Set to `true` whenever `origins` changes state.
///
/// Returns:
/// `true` if this `(module, name)` transitioned or was newly inserted.
fn merge_origin(
    origins: &mut Map<(String, String), Origin>,
    module: &str,
    name: &str,
    incoming: Origin,
    changed: &mut bool,
) -> bool {
    let key = (module.to_owned(), name.to_owned());
    match origins.get_mut(&key) {
        None => {
            origins.insert(key, incoming);
            *changed = true;
            true
        }
        Some(existing) => {
            if *existing == incoming || matches!(existing, Origin::Ambiguous) {
                false
            } else {
                *existing = Origin::Ambiguous;
                *changed = true;
                true
            }
        }
    }
}

/// True when `specifier` matches an explicit `compilerOptions.paths` entry on
/// `tc` (distinguishing broken internal tsconfig path aliases such as `@/missing`
/// from unindexed external npm packages, even when `baseUrl` is configured).
///
/// Args:
/// - `tc`: Active resolved [`TsConfig`] owning the importing file.
/// - `specifier`: Raw module specifier written in an import or re-export.
///
/// Returns:
/// `true` if `tc` defines a `paths` pattern matching `specifier`.
fn matches_tsconfig_paths(tc: &TsConfig, specifier: &str) -> bool {
    if specifier.starts_with('.') {
        return false;
    }
    let Some(paths) = &tc.compiler_options.paths else {
        return false;
    };
    paths.keys().any(|pattern| {
        if let Some((prefix, suffix)) = pattern.split_once('*') {
            specifier.len() >= prefix.len() + suffix.len()
                && specifier.starts_with(prefix)
                && specifier.ends_with(suffix)
        } else {
            pattern == specifier
        }
    })
}

/// Construct the link key matching [`mod@crate::extract`] for `(source, name)`.
///
/// Args:
/// - `source`: Raw module specifier string.
/// - `name`: Imported/re-exported member name, or `""` for namespace/module links.
///
/// Returns:
/// Specifier key stored in `File::links`.
fn link_key(source: &str, name: &str) -> String {
    if name.is_empty() {
        source.to_owned()
    } else {
        format!("{source}.{name}")
    }
}

/// Recorded resolution metadata for one raw specifier entry in a file.
struct SpecifierResolution {
    /// Raw module specifier written in source.
    source: String,
    /// Exported symbol name (or `""` / internal marker).
    name: String,
    /// Resolved target module name when inside the snapshot.
    target_mod: Option<String>,
    /// True for relative paths, resolved snapshot modules, or matched tsconfig aliases.
    internal_or_alias: bool,
}

/// Named re-export metadata collected from [`REEXPORT_PREFIX`] entries.
struct ReexportEntry {
    /// Exported symbol name exposed by the barrel module.
    exported: String,
    /// Normal specifier link key (`source.name` or `source`) used in sites/links.
    raw_key: String,
    /// Name imported from the target module (`""` for `export * as ns`).
    imported_name: String,
    /// Resolved target module name when inside the snapshot.
    target_mod: Option<String>,
    /// True for relative paths, resolved snapshot modules, or matched tsconfig aliases.
    internal_or_alias: bool,
}

/// Collect top-level names locally declared or lexically bound by a file so
/// wildcard exports (`export *`) do not overwrite local bindings in `module_exports`.
///
/// Args:
/// - `file`: Linked file whose local declarations and bindings are inspected.
///
/// Returns:
/// Set of top-level local identifiers present in `file`'s module scope.
fn local_module_names(file: &codalu_core::resolve::File) -> Set<String> {
    let f = &file.facts;
    let mut names = Set::new();
    names.extend(
        f.units
            .iter()
            .filter(|u| !u.name.is_empty() && !u.name.contains('.'))
            .map(|u| u.name.clone()),
    );
    for table_keys in [
        f.imports.keys().collect::<Vec<_>>(),
        f.types.keys().collect::<Vec<_>>(),
        f.type_aliases.keys().collect::<Vec<_>>(),
        f.value_aliases.keys().collect::<Vec<_>>(),
    ] {
        for k in table_keys {
            if !k.contains('.') {
                names.insert(k.clone());
            }
        }
    }
    names
}

/// Resolve all JS/TS module specifiers, named re-exports, and transitive
/// `export *` chains against the exact files and retained `tsconfig.json` configs
/// in `files`.
///
/// Updates each file's `links` and `module_exports` in place (via `Arc::make_mut`
/// for files with specifiers):
/// - Returns immediately with no gaps if no file has any recorded specifiers or
///   retained config.
/// - Inspects every retained `tsconfig.json`/`jsconfig.json` (and its
///   `diagnostics()` for broken `extends`/`references`), recording at most one
///   gap per offending config and falling back to a plain resolver when needed.
/// - Propagates canonical origins across named re-exports and `export *` graphs
///   in an `Absent -> Unique -> Ambiguous` lattice so barrel cycles (`a <-> b`)
///   and diamond `export *` converge to identical origins without false
///   ambiguity gaps.
/// - Forwards downstream `File::links` through canonical re-export origins
///   without polluting intermediate barrel scopes, populates `module_exports` for
///   non-shadowed `export *` symbols, and links whole-module CommonJS imports
///   to `"module.exports"` when the target exports a single CommonJS value.
/// - Validates both relative (`./`, `../`) and path-aliased / internal-module
///   re-exports, recording a gap and clearing the link when the target module
///   or symbol is missing.
///
/// Args:
/// - `files`: Complete snapshot file map updated with resolved `links` and `module_exports`.
///
/// Returns:
/// `(path, diagnostic)` pairs for each invalid/broken `tsconfig.json`,
/// unresolved re-export, and ambiguous wildcard re-export encountered.
pub fn link_modules(files: &mut Files) -> Vec<(String, String)> {
    if !files.iter().any(|(path, f)| {
        !f.facts.specifiers.is_empty()
            || (f.facts.raw_config.is_some() && is_tsconfig_entry(Path::new(path)))
    }) {
        return vec![];
    }
    // Oxc expects absolute paths, even in a synthetic filesystem.
    let root = Path::new(if cfg!(windows) { "C:/" } else { "/" });
    let mut paths = Paths::default();
    let mut modules = Map::new();
    let mut exports = Map::<String, Set<String>>::new();
    let mut local_bound = Map::new();
    for (path, file) in files.iter() {
        let full = root.join(path);
        if crate::handles(Path::new(path)) {
            insert_path(&mut paths.meta, &full);
            modules.insert(full, file.module.clone());
            exports.insert(file.module.clone(), file.facts.exports.clone());
            local_bound.insert(file.module.clone(), local_module_names(file));
        } else if let Some(raw) = &file.facts.raw_config {
            insert_path(&mut paths.meta, &full);
            paths.configs.insert(full, raw.clone());
        }
    }
    let has_tsconfig = !paths.configs.is_empty();
    let fallback_meta = has_tsconfig.then(|| paths.meta.clone());
    let config_paths: Vec<PathBuf> = paths.configs.keys().cloned().collect();
    let resolver = ResolverGeneric::new_with_file_system(paths, resolve_options(has_tsconfig));
    let mut fallback: Option<ResolverGeneric<Paths>> = None;
    let mut bad_configs = Set::new();
    let mut gaps = vec![];
    for cfg in config_paths.iter().filter(|p| is_tsconfig_entry(p)) {
        match resolver.resolve_tsconfig(cfg) {
            Ok(tc) => collect_tsconfig_diagnostics(root, &mut bad_configs, &mut gaps, &tc),
            Err(ResolveError::TsconfigLoadFailed { path, .. }) => {
                record_config_gap(
                    root,
                    &mut bad_configs,
                    &mut gaps,
                    &path,
                    "invalid tsconfig".into(),
                );
            }
            Err(err) => {
                record_config_gap(
                    root,
                    &mut bad_configs,
                    &mut gaps,
                    cfg,
                    format!("invalid tsconfig: {err}"),
                );
            }
        }
    }
    let mut spec_meta: Map<String, Map<String, SpecifierResolution>> = Map::new();
    let mut named_reexports: Map<String, Vec<ReexportEntry>> = Map::new();
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty() {
            continue;
        }
        let file = Arc::make_mut(file);
        file.links.clear();
        file.module_exports.clear();
        let full = root.join(path);
        let active_tsconfig = if has_tsconfig {
            match resolver.find_tsconfig(&full) {
                Ok(Some(tc)) => {
                    collect_tsconfig_diagnostics(root, &mut bad_configs, &mut gaps, &tc);
                    Some(tc)
                }
                Ok(None) => None,
                Err(ResolveError::TsconfigLoadFailed { path: cfg, .. }) => {
                    record_config_gap(
                        root,
                        &mut bad_configs,
                        &mut gaps,
                        &cfg,
                        "invalid tsconfig".into(),
                    );
                    None
                }
                Err(_) => None,
            }
        } else {
            None
        };
        let file_meta = spec_meta.entry(path.clone()).or_default();
        for (raw, (source, name)) in &file.facts.specifiers {
            let resolved = match resolver.resolve_file(&full, source) {
                Ok(res) => Ok(res),
                Err(ResolveError::TsconfigLoadFailed { path: cfg, .. }) => {
                    record_config_gap(
                        root,
                        &mut bad_configs,
                        &mut gaps,
                        &cfg,
                        "invalid tsconfig".into(),
                    );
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
            let target_mod = resolved
                .as_ref()
                .ok()
                .and_then(|r| modules.get(r.path()))
                .cloned();
            let matched_alias = matches!(&resolved, Err(ResolveError::MatchedAliasNotFound(..)))
                || active_tsconfig
                    .as_ref()
                    .is_some_and(|tc| matches_tsconfig_paths(tc, source));
            let internal_or_alias =
                source.starts_with('.') || target_mod.is_some() || matched_alias;
            if let Some(exported) = raw.strip_prefix(REEXPORT_PREFIX) {
                named_reexports
                    .entry(file.module.clone())
                    .or_default()
                    .push(ReexportEntry {
                        exported: exported.to_owned(),
                        raw_key: link_key(source, name),
                        imported_name: name.clone(),
                        target_mod,
                        internal_or_alias,
                    });
                continue;
            }
            let base = target_mod
                .as_deref()
                .map_or_else(|| source.replace('/', "."), str::to_owned);
            let link_dest = if name == CJS_EXPORT_MARKER {
                base
            } else {
                join(&base, name)
            };
            file.links.insert(raw.clone(), link_dest);
            file_meta.insert(
                raw.clone(),
                SpecifierResolution {
                    source: source.clone(),
                    name: name.clone(),
                    target_mod,
                    internal_or_alias,
                },
            );
        }
    }

    let mut origins = Map::<(String, String), Origin>::new();
    let mut forward_edges = Vec::new();
    let mut is_reexport = Set::<(String, String)>::new();
    let mut dummy_changed = false;
    for (module, entries) in &named_reexports {
        for entry in entries {
            is_reexport.insert((module.clone(), entry.exported.clone()));
            if let Some(tmod) = &entry.target_mod {
                if entry.imported_name.is_empty() {
                    merge_origin(
                        &mut origins,
                        module,
                        &entry.exported,
                        Origin::Unique(tmod.clone()),
                        &mut dummy_changed,
                    );
                } else {
                    forward_edges.push((
                        module.clone(),
                        entry.exported.clone(),
                        tmod.clone(),
                        entry.imported_name.clone(),
                    ));
                }
            }
        }
    }
    for (path, file) in files.iter() {
        let Some(fmeta) = spec_meta.get(path) else {
            continue;
        };
        for exported in &file.facts.exports {
            if is_reexport.contains(&(file.module.clone(), exported.clone())) {
                continue;
            }
            for local in std::iter::once(exported)
                .chain(file.facts.value_aliases.get(exported).into_iter().flatten())
            {
                let locally_declared = file.facts.units.iter().any(|u| u.name == *local)
                    || file.facts.types.contains_key(local)
                    || file.facts.type_aliases.contains_key(local);
                if locally_declared {
                    continue;
                }
                if let Some(raw) = file.facts.imports.get(local)
                    && let Some(meta) = fmeta.get(raw)
                {
                    is_reexport.insert((file.module.clone(), exported.clone()));
                    if let Some(tmod) = &meta.target_mod {
                        if meta.name.is_empty() || meta.name == CJS_EXPORT_MARKER {
                            merge_origin(
                                &mut origins,
                                &file.module,
                                exported,
                                Origin::Unique(tmod.clone()),
                                &mut dummy_changed,
                            );
                        } else {
                            forward_edges.push((
                                file.module.clone(),
                                exported.clone(),
                                tmod.clone(),
                                meta.name.clone(),
                            ));
                        }
                    }
                }
            }
        }
    }
    for file in files.values() {
        for exported in &file.facts.exports {
            if !is_reexport.contains(&(file.module.clone(), exported.clone())) {
                origins.insert(
                    (file.module.clone(), exported.clone()),
                    Origin::Unique(join(&file.module, exported)),
                );
            }
        }
    }

    let mut changed = true;
    while changed {
        changed = false;
        for (module, exported, tmod, name) in &forward_edges {
            if let Some(origin) = origins.get(&(tmod.clone(), name.clone())).cloned() {
                merge_origin(&mut origins, module, exported, origin, &mut changed);
                changed |= exports
                    .entry(module.clone())
                    .or_default()
                    .insert(exported.clone());
            }
        }
        for (path, file) in files.iter() {
            if file.facts.export_all.is_empty() {
                continue;
            }
            let Some(fmeta) = spec_meta.get(path) else {
                continue;
            };
            for raw in &file.facts.export_all {
                let Some(meta) = fmeta.get(raw) else {
                    continue;
                };
                let Some(target) = &meta.target_mod else {
                    continue;
                };
                let Some(inherited) = exports.get(target) else {
                    continue;
                };
                let names = inherited
                    .iter()
                    .filter(|n| {
                        *n != "default"
                            && *n != "module.exports"
                            && !file.facts.exports.contains(*n)
                    })
                    .cloned()
                    .collect::<Vec<_>>();
                for n in names {
                    let key = (target.clone(), n.clone());
                    let target_origin = if let Some(origin) = origins.get(&key) {
                        origin.clone()
                    } else if is_reexport.contains(&key) {
                        continue;
                    } else {
                        Origin::Unique(join(target, &n))
                    };
                    merge_origin(&mut origins, &file.module, &n, target_origin, &mut changed);
                    changed |= exports.entry(file.module.clone()).or_default().insert(n);
                }
            }
        }
    }

    // Wait for transitive named and wildcard origins before validating re-exports
    // and rewriting consumer links to each symbol's canonical definition.
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty() {
            continue;
        }
        let file = Arc::make_mut(file);
        let bound = local_bound.get(&file.module);
        if !file.facts.export_all.is_empty()
            && let Some(mod_exports) = exports.get(&file.module)
        {
            for name in mod_exports {
                if file.facts.exports.contains(name) {
                    continue;
                }
                match origins.get(&(file.module.clone(), name.clone())) {
                    Some(Origin::Ambiguous) => {
                        file.module_exports.insert(name.clone(), String::new());
                        gaps.push((path.clone(), format!("ambiguous wildcard re-export {name}")));
                    }
                    Some(Origin::Unique(origin))
                        if !bound.is_some_and(|locals| locals.contains(name)) =>
                    {
                        file.module_exports.insert(name.clone(), origin.clone());
                    }
                    _ => {}
                }
            }
        }

        if let Some(entries) = named_reexports.get(&file.module) {
            for entry in entries {
                if !bound.is_some_and(|locals| locals.contains(&entry.exported))
                    && let Some(Origin::Unique(origin)) =
                        origins.get(&(file.module.clone(), entry.exported.clone()))
                {
                    file.module_exports
                        .entry(entry.exported.clone())
                        .or_insert_with(|| origin.clone());
                }
            }
        }

        let Some(fmeta) = spec_meta.get(path) else {
            continue;
        };
        for (raw, meta) in fmeta {
            if meta.name == CJS_EXPORT_MARKER {
                let resolved = match &meta.target_mod {
                    Some(tmod)
                        if exports
                            .get(tmod)
                            .is_some_and(|names| names.contains("module.exports")) =>
                    {
                        match origins.get(&(tmod.clone(), "module.exports".to_owned())) {
                            Some(Origin::Unique(target)) => target.clone(),
                            _ => join(tmod, "module.exports"),
                        }
                    }
                    Some(tmod) => tmod.clone(),
                    None => meta.source.replace('/', "."),
                };
                file.links.insert(raw.clone(), resolved);
            } else if !meta.name.is_empty()
                && let Some(tmod) = &meta.target_mod
                && let Some(Origin::Unique(canonical)) =
                    origins.get(&(tmod.clone(), meta.name.clone()))
            {
                file.links.insert(raw.clone(), canonical.clone());
            }
        }

        let mut checked = Set::new();
        if let Some(entries) = named_reexports.get(&file.module) {
            for entry in entries {
                if entry.internal_or_alias && checked.insert(entry.raw_key.clone()) {
                    let valid = entry.target_mod.as_ref().is_some_and(|tmod| {
                        entry.imported_name.is_empty()
                            || exports
                                .get(tmod)
                                .is_some_and(|names| names.contains(&entry.imported_name))
                    });
                    if !valid {
                        gaps.push((
                            path.clone(),
                            format!("unresolved re-export {}", entry.raw_key),
                        ));
                        if let Some(dest) = file.links.get_mut(&entry.raw_key) {
                            dest.clear();
                        }
                    }
                }
            }
        }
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
            let Some(meta) = fmeta.get(raw) else {
                continue;
            };
            if !meta.internal_or_alias || !checked.insert(raw.clone()) {
                continue;
            }
            let valid = meta.target_mod.as_ref().is_some_and(|tmod| {
                meta.name.is_empty()
                    || meta.name == CJS_EXPORT_MARKER
                    || exports
                        .get(tmod)
                        .is_some_and(|names| names.contains(&meta.name))
            });
            if !valid {
                gaps.push((path.clone(), format!("unresolved re-export {raw}")));
                if let Some(dest) = file.links.get_mut(raw) {
                    dest.clear();
                }
            }
        }
    }
    gaps
}
