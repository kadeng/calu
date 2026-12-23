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

/// Recorded resolution metadata for one raw specifier entry in a file.
struct SpecifierResolution {
    /// Exported symbol name (or `""` for namespace/whole-module imports).
    name: String,
    /// Resolved target module name when inside the snapshot.
    target_mod: Option<String>,
    /// True for relative paths, resolved snapshot modules, or matched tsconfig aliases.
    internal_or_alias: bool,
}

/// Named re-export metadata collected from [`codalu_core::Facts::reexports`].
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

/// Resolve all JS/TS module specifiers, named re-exports, CommonJS single-value
/// exports, and transitive `export *` chains against the exact files and retained
/// `tsconfig.json` configs in `files`.
///
/// Updates each file's `links`, `module_exports`, and `default_export` in place
/// (via `Arc::make_mut` for files with specifiers, re-exports, or CJS exports):
/// - Returns immediately with no gaps if no file has any recorded specifiers,
///   re-exports, CJS exports, or retained config.
/// - Inspects every retained `tsconfig.json`/`jsconfig.json` (and its
///   `diagnostics()` for broken `extends`/`references`), recording at most one
///   gap per offending config and falling back to a plain resolver when needed.
/// - Propagates canonical origins across named re-exports and `export *` graphs
///   in an `Absent -> Unique -> Ambiguous` lattice so barrel cycles (`a <-> b`)
///   and diamond `export *` converge to identical origins without false
///   ambiguity gaps. A CommonJS single-value export takes part as the
///   module's `default`, unless the module exports a `default` of its own.
/// - Populates `File::module_exports` (kept separate from local lexical scope so
///   re-exports never shadow private locals while still resolving `import * as`),
///   populates `File::default_export` for CommonJS single-value exports, and
///   forwards downstream named `File::links` through canonical re-export origins.
/// - Validates both relative (`./`, `../`) and path-aliased / internal-module
///   re-exports, recording a gap and clearing the link when the target module
///   or symbol is missing.
///
/// Args:
/// - `files`: Complete snapshot file map updated with resolved `links`,
///   `module_exports`, and `default_export`.
///
/// Returns:
/// `(path, diagnostic)` pairs for each invalid/broken `tsconfig.json`,
/// unresolved re-export, and ambiguous wildcard re-export encountered.
pub fn link_modules(files: &mut Files) -> Vec<(String, String)> {
    if !files.iter().any(|(path, f)| {
        !f.facts.specifiers.is_empty()
            || !f.facts.reexports.is_empty()
            || f.facts.cjs_export.is_some()
            || (f.facts.raw_config.is_some() && is_tsconfig_entry(Path::new(path)))
    }) {
        return vec![];
    }
    // Oxc expects absolute paths, even in a synthetic filesystem.
    let root = Path::new(if cfg!(windows) { "C:/" } else { "/" });
    let mut paths = Paths::default();
    let mut modules = Map::new();
    let mut exports = Map::<String, Set<String>>::new();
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
        if file.facts.specifiers.is_empty()
            && file.facts.reexports.is_empty()
            && file.facts.cjs_export.is_none()
        {
            continue;
        }
        let file = Arc::make_mut(file);
        file.links.clear();
        file.module_exports.clear();
        file.default_export = None;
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
        let mut resolve_spec = |source: &str| -> (Option<String>, bool) {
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
            (target_mod, internal_or_alias)
        };
        let file_meta = spec_meta.entry(path.clone()).or_default();
        for (raw, (source, name)) in &file.facts.specifiers {
            let (target_mod, internal_or_alias) = resolve_spec(source);
            let base = target_mod
                .as_deref()
                .map_or_else(|| source.replace('/', "."), str::to_owned);
            file.links.insert(raw.clone(), join(&base, name));
            file_meta.insert(
                raw.clone(),
                SpecifierResolution {
                    name: name.clone(),
                    target_mod,
                    internal_or_alias,
                },
            );
        }
        for (exported, (source, name)) in &file.facts.reexports {
            let raw_key = join(source, name);
            let (target_mod, internal_or_alias) = file_meta.get(&raw_key).map_or_else(
                || resolve_spec(source),
                |meta| (meta.target_mod.clone(), meta.internal_or_alias),
            );
            named_reexports
                .entry(file.module.clone())
                .or_default()
                .push(ReexportEntry {
                    exported: exported.clone(),
                    raw_key,
                    imported_name: name.clone(),
                    target_mod,
                    internal_or_alias,
                });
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
                        if meta.name.is_empty() {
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
        // ESM importers and barrels read a CommonJS single-value export as `default`.
        if let Some(cjs_target) = &file.facts.cjs_export
            && !file.facts.exports.contains("default")
        {
            let key = (file.module.clone(), "default".to_owned());
            origins
                .entry(key)
                .or_insert_with(|| Origin::Unique(join(&file.module, cjs_target)));
            exports
                .entry(file.module.clone())
                .or_default()
                .insert("default".into());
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
                    .filter(|n| *n != "default" && !file.facts.exports.contains(*n))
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

    // Wait for transitive named and wildcard origins before validating re-exports,
    // populating `module_exports` / `default_export`, and rewriting consumer links.
    for (path, file) in files.iter_mut() {
        if file.facts.specifiers.is_empty()
            && file.facts.reexports.is_empty()
            && file.facts.cjs_export.is_none()
        {
            continue;
        }
        let file = Arc::make_mut(file);
        if let Some(cjs_target) = &file.facts.cjs_export {
            let dest = join(&file.module, cjs_target);
            file.default_export = Some(dest.clone());
            // Expose `"default"` externally so ESM `import f from "./cjs"` and
            // `(await import("./cjs")).default()` also reach the CommonJS export.
            if !file.facts.exports.contains("default") {
                file.module_exports.insert("default".into(), dest);
            }
        }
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
                    Some(Origin::Unique(origin)) => {
                        file.module_exports.insert(name.clone(), origin.clone());
                    }
                    _ => {}
                }
            }
        }

        if let Some(entries) = named_reexports.get(&file.module) {
            for entry in entries {
                if let Some(Origin::Unique(origin)) =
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
            if !meta.name.is_empty()
                && let Some(tmod) = &meta.target_mod
                && let Some(Origin::Unique(canonical)) =
                    origins.get(&(tmod.clone(), meta.name.clone()))
            {
                file.links.insert(raw.clone(), canonical.clone());
            }
        }

        // Validate both explicit `export ... from` entries and imported-then-exported
        // symbols / `export *` specifiers in one pass.
        let mut checked = Set::new();
        let mut validate_reexport =
            |raw_key: &str, target_mod: Option<&str>, imported_name: &str, internal: bool| {
                if !internal || !checked.insert(raw_key.to_owned()) {
                    return;
                }
                let valid = target_mod.is_some_and(|tmod| {
                    imported_name.is_empty()
                        || exports
                            .get(tmod)
                            .is_some_and(|names| names.contains(imported_name))
                });
                if !valid {
                    gaps.push((path.clone(), format!("unresolved re-export {raw_key}")));
                    if let Some(dest) = file.links.get_mut(raw_key) {
                        dest.clear();
                    }
                }
            };
        if let Some(entries) = named_reexports.get(&file.module) {
            for entry in entries {
                validate_reexport(
                    &entry.raw_key,
                    entry.target_mod.as_deref(),
                    &entry.imported_name,
                    entry.internal_or_alias,
                );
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
            if let Some(meta) = fmeta.get(raw) {
                validate_reexport(
                    raw,
                    meta.target_mod.as_deref(),
                    &meta.name,
                    meta.internal_or_alias,
                );
            }
        }
    }
    gaps
}
