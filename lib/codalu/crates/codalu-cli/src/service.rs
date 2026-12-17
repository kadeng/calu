//! Own checkout snapshots for a command or a long-lived stdio worker.
//!
//! An editor may ask about A and C after replacing A with B and then C.
//! Keep every acquired version until its last release. An overlay changes
//! only the supplied paths. A refresh reads the checkout again. Queries use
//! the exact versions named by the client, including their coverage gaps.
//!
//! The worker can read hidden and ignored files and explicit dependency
//! roots. It neither writes project files nor runs the code it indexes.
//! The CLI writes JSON results to stdout. Parser diagnostics may reach stderr.

mod config;
mod dependencies;
mod layout;
mod rust;
mod yaml;
use codalu_core::{
    Facts, digest,
    resolve::{DuckTypeOptions, File, Files, ProtocolConfig, View},
};
use rayon::prelude::*;
use serde_json::{Value as V, json};
use std::{
    collections::{BTreeMap as Map, BTreeSet},
    io::{self, BufRead, Write},
    path::{Component, Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant, SystemTime},
};

/// A request failure fit to report as a JSON-RPC error or a CLI diagnostic.
type Result<T> = std::result::Result<T, String>;
/// Standing limits returned alongside results even if every file parsed successfully.
const LIMITS: &[&str] = &[
    "experimental tracking only",
    "dynamic names and generated code",
    "external callers",
    "unindexed dependencies and callbacks",
    "unchecked declarations",
    "partial flow, generic, structural and imported types",
    "unsupported languages and macros",
];

/// Select files eligible for indexing before opening them.
///
/// Args:
/// - `p`: Candidate file path.
///
/// Returns:
/// True for a case-sensitive extension that has an adapter.
fn supported(p: &Path) -> bool {
    matches!(
        p.extension().and_then(|e| e.to_str()),
        Some(
            "rs" | "py"
                | "pyi"
                | "ts"
                | "tsx"
                | "js"
                | "jsx"
                | "mts"
                | "cts"
                | "mjs"
                | "cjs"
                | "yaml"
                | "yml"
                | "json"
                | "xml"
        )
    )
}
/// Name a file before assigning its project prefix. Package initializers
/// name their parent directory. Rust uses the crate mapping. Configuration uses
/// a separate namespace so app.yaml cannot obscure app.py.
///
/// Args:
/// - `p`: Path relative to the applicable import root.
///
/// Returns:
/// Dotted import name, file stem or configuration ID.
fn module(p: &str) -> String {
    if config::supported(p) {
        return format!("@config/{p}");
    }
    if p.ends_with(".rs") {
        return codalu_rust::module(p);
    }
    let n = p.rsplit_once('.').map_or(p, |x| x.0);
    n.strip_suffix("/__init__").unwrap_or(n).replace('/', ".")
}
/// Reusable syntax keyed by dialect and raw content digest. A checkout's
/// paths, resolved links and review settings must never be shared by this key.
type Pool = Map<(String, String), Arc<Facts>>;

/// Identify TypeScript/JavaScript compiler configuration files whose raw JSONC text
/// should be kept in the snapshot for `tsconfig.json` path-alias resolution.
///
/// Args:
/// - `path`: Checkout-relative file path.
///
/// Returns:
/// True for `tsconfig*.json`, `jsconfig*.json` and `*.tsconfig.json` files.
fn is_ts_config(path: &str) -> bool {
    let name = Path::new(path)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("");
    (name.starts_with("tsconfig")
        || name.starts_with("jsconfig")
        || name.ends_with(".tsconfig.json"))
        && name.ends_with(".json")
}

/// Separate syntax cache entries that require different parser settings.
///
/// Args:
/// - `path`: Source path with its extension.
///
/// Returns:
/// Parser dialect key that distinguishes TypeScript declarations and config from source.
fn dialect(path: &str) -> String {
    if is_ts_config(path) {
        return "tsconfig".into();
    }
    if path.ends_with(".d.ts") || path.ends_with(".d.mts") || path.ends_with(".d.cts") {
        return format!("d.{}", path.rsplit('.').next().unwrap());
    }
    path.rsplit('.').next().unwrap_or("").to_owned()
}

/// Index the supplied contents without opening the path. Reuse whole
/// files only for an unchanged path and settings. Otherwise share syntax
/// alone. Decoding and syntax failures and caught parser panics leave
/// word hits and a gap. A panic hook can emit a diagnostic.
///
/// Args:
/// - `path`: Path selecting the parser and provisional module name.
/// - `data`: Exact source bytes.
/// - `old`: Previous file at this path under the same settings, if any.
/// - `review`: Whether the source is in judgement scope.
/// - `pool`: Syntax cache from live views.
///
/// Returns:
/// The indexed file with content identity and any syntax gaps.
fn parse(path: &str, data: &[u8], old: Option<&Arc<File>>, review: bool, pool: &Pool) -> Arc<File> {
    let hash = digest(data);
    if let Some(old) = old
        && old.hash == hash
    {
        return old.clone();
    }
    let python = path.ends_with(".py") || path.ends_with(".pyi");
    if !pool.is_empty()
        && let Some(facts) = pool.get(&(dialect(path), hash.clone()))
    {
        return Arc::new(File {
            module: module(path),
            links: Map::new(),
            star_exports: Map::new(),
            is_test: false,
            review,
            facts: facts.clone(),
            hash,
        });
    }
    let facts = std::panic::catch_unwind(|| {
        if python {
            match codalu_python::decode(data) {
                Ok(s) => codalu_python::extract(&s, path.ends_with(".pyi")),
                Err(e) => Facts::broken(&String::from_utf8_lossy(data), format!("{e:?}")),
            }
        } else if let Ok(text) = std::str::from_utf8(data) {
            if path.ends_with(".rs") {
                codalu_rust::extract(text)
            } else if path.ends_with(".xml") {
                config::xml(text)
            } else if is_ts_config(path) {
                let mut facts = Facts::new(text);
                facts.raw_config = Some(text.to_owned());
                facts.finish(text)
            } else if config::supported(path) {
                yaml::extract(text)
            } else {
                codalu_typescript::extract(text, Path::new(path))
            }
        } else {
            Facts::broken(&String::from_utf8_lossy(data), "invalid UTF-8".into())
        }
    })
    .unwrap_or_else(|_| Facts::broken(&String::from_utf8_lossy(data), "parser panic".into()));
    Arc::new(File {
        module: module(path),
        links: Map::new(),
        star_exports: Map::new(),
        is_test: false,
        review,
        facts: Arc::new(facts),
        hash,
    })
}
/// Metadata used to decide when a disk read can be skipped. An overlay
/// has no stamp for an edited path, even if the file exists on disk.
#[derive(Clone, PartialEq)]
struct Stamp {
    length: u64,
    modified: SystemTime,
    #[cfg(unix)]
    identity: (u64, u64, i64, i64),
}
impl Stamp {
    /// Read the metadata needed to detect a change without following a final symlink.
    ///
    /// Args:
    /// - `path`: Disk path to the regular file.
    ///
    /// Returns:
    /// A disk fingerprint or an I/O error for unavailable metadata or non-files.
    fn read(path: &Path) -> io::Result<Self> {
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        let meta = path.symlink_metadata()?;
        if !meta.is_file() {
            return Err(io::Error::other("file changed during scan"));
        }
        Ok(Self {
            length: meta.len(),
            modified: meta.modified()?,
            #[cfg(unix)]
            identity: (meta.dev(), meta.ino(), meta.ctime(), meta.ctime_nsec()),
        })
    }
}
/// A view plus the checkout identity, settings and disk observations needed
/// to derive its successor. The ID identifies contents, not an individual
/// acquisition. Scan timings and stamps may differ for the same ID.
struct Snapshot {
    stamps: Map<String, Stamp>,
    scanned: SystemTime,
    root: PathBuf,
    settings: V,
    id: String,
    index: Arc<View>,
    /// True when the walk and file reads succeeded without I/O errors.
    io_clean: bool,
    /// Link and dependency gaps produced for this snapshot's module graph.
    link_gaps: Vec<V>,
    /// Digest of each (path, content hash), in the same order as the file map.
    file_ids: Vec<[u8; 32]>,
    timings: Map<&'static str, u128>,
    elapsed: u128,
}
/// Check a required string parameter before using it.
///
/// Args:
/// - `p`: JSON object with the request parameters.
/// - `key`: Required field name.
///
/// Returns:
/// Borrowed string or an error naming the field.
fn string<'a>(p: &'a V, key: &str) -> Result<&'a str> {
    p[key]
        .as_str()
        .ok_or_else(|| format!("missing string {key}"))
}
/// Parse `declared_bindings` and `excluded_bindings` arrays from view settings.
///
/// Args:
/// - `settings`: View settings JSON object.
///
/// Returns:
/// Parsed protocol bindings and exclusions, or an error on malformed entries.
fn protocol_config(settings: &V) -> Result<ProtocolConfig> {
    let parse_pairs = |key: &str| -> Result<Vec<(String, String)>> {
        let mut out = vec![];
        if let Some(items) = settings[key].as_array() {
            for item in items {
                out.push((
                    string(item, "provider")?.to_owned(),
                    string(item, "protocol")?.to_owned(),
                ));
            }
        }
        Ok(out)
    };
    Ok(ProtocolConfig {
        declared: parse_pairs("declared_bindings")?,
        excluded: parse_pairs("excluded_bindings")?,
    })
}

impl Snapshot {
    /// Derive the file portion of a view ID in path order. Reuse the individual
    /// digests of shared files so an edit doesn't need to fetch every content
    /// hash from memory. A move changes the digest even with identical bytes.
    ///
    /// Args:
    /// - `files`: Sources and dependency declarations after linking.
    /// - `base`: Optional snapshot for reusing digests of unmodified paths.
    ///
    /// Returns:
    /// One fixed-size digest for each path and its exact file hash.
    fn file_ids(files: &Files, base: Option<&Self>) -> Vec<[u8; 32]> {
        let mut old = base
            .into_iter()
            .flat_map(|s| s.index.files.iter().zip(&s.file_ids));
        files
            .iter()
            .map(|(path, file)| {
                if let Some(((before, prev), digest)) = old.next()
                    && path == before
                    && Arc::ptr_eq(file, prev)
                {
                    return *digest;
                }
                let mut h = blake3::Hasher::new();
                h.update(&(path.len() as u64).to_le_bytes());
                h.update(path.as_bytes());
                h.update(file.hash.as_bytes());
                *h.finalize().as_bytes()
            })
            .collect()
    }

    /// Open, refresh or overlay a checkout without changing the base.
    /// Disk scans include hidden and ignored files but skip Git metadata and
    /// symlinks. An overlay changes only the supplied sources in memory.
    /// Either may read configured dependency directories outside the checkout.
    /// No project code runs and no files are written.
    ///
    /// Args:
    /// - `p`: Open settings or view options. Omit `files` for a disk refresh.
    /// - `base`: Prior snapshot for a refresh or overlay, absent on a fresh open.
    /// - `pool`: Reusable syntax from other snapshots.
    ///
    /// Returns:
    /// The content ID and snapshot. Invalid paths or settings fail the request.
    /// Per-file read and parse failures remain visible as coverage gaps.
    fn read(p: &V, base: Option<&Self>, pool: &Pool) -> Result<(String, Self)> {
        let start = Instant::now();
        let mut timings = Map::new();
        let mut scanned = SystemTime::now();
        let mut stamps = Map::new();
        let (root, settings) = if let Some(v) = base {
            let mut merged = v.settings.clone();
            if p.get("declared_bindings").is_some() {
                merged["declared_bindings"] = p["declared_bindings"].clone();
            }
            if p.get("excluded_bindings").is_some() {
                merged["excluded_bindings"] = p["excluded_bindings"].clone();
            }
            (v.root.clone(), merged)
        } else {
            let path = Path::new(string(p, "root")?)
                .canonicalize()
                .map_err(|e| e.to_string())?;
            if !path.is_dir() {
                return Err("root must be a directory".into());
            }
            (
                path,
                json!({"analysis":p["analysis"],"judgement":p["judgement"],"search_roots":p["search_roots"],"source_roots":p["source_roots"],"test_roots":p["test_roots"],"projects":p["projects"],"exclude":p["exclude"],"config_names":p["config_names"],"preserving_decorators":p["preserving_decorators"],"idioms":p["idioms"],"declared_bindings":p["declared_bindings"],"excluded_bindings":p["excluded_bindings"]}),
            )
        };
        let proto_cfg = protocol_config(&settings)?;
        let layout = Arc::new(layout::Layout::parse(&settings)?);
        let mut gaps = vec![];
        let mut read_start = start;
        let mut files = if let Some(overlay) = p.get("files").filter(|_| base.is_some()) {
            let previous = base.ok_or("overlay requires base")?;
            let mut files = previous.index.files.clone();
            stamps = previous.stamps.clone();
            scanned = previous.scanned;
            gaps = base
                .unwrap()
                .index
                .gaps
                .iter()
                .filter(|g| g.get("io").is_some())
                .cloned()
                .collect();
            for (path, value) in overlay.as_object().ok_or("files must be an object")? {
                if !Path::new(path)
                    .components()
                    .all(|c| matches!(c, Component::Normal(_)))
                    || !supported(Path::new(path))
                    || cfg!(windows) && path.contains('\\')
                    || path.starts_with("@deps/")
                    || path.split('/').any(|p| matches!(p, "" | ".git" | "."))
                    || !layout.includes(Path::new(path), false)
                {
                    return Err(format!("invalid overlay path {path}"));
                }
                gaps.retain(|g| g["path"] != *path);
                stamps.remove(path);
                if value.is_null() {
                    files.remove(path);
                } else {
                    let data = value.as_str().ok_or("expected source or null")?.as_bytes();
                    let file = parse(path, data, files.get(path), layout.reviews(path), pool);
                    files.insert(path.clone(), file);
                }
            }
            files
        } else {
            let mut paths = vec![];
            let filter_root = root.clone();
            let filter = layout.clone();
            for entry in ignore::WalkBuilder::new(&root)
                .standard_filters(false)
                .follow_links(false)
                .filter_entry(move |e| {
                    let rel = e.path().strip_prefix(&filter_root).unwrap_or(e.path());
                    e.file_name() != ".git"
                        && filter.includes(rel, e.file_type().is_some_and(|t| t.is_dir()))
                })
                .build()
            {
                match entry {
                    Ok(e) if e.file_type().is_some_and(|t| t.is_file()) && supported(e.path()) => {
                        let path = e
                            .path()
                            .strip_prefix(&root)
                            .unwrap()
                            .to_str()
                            .ok_or("non-UTF8 path")?;
                        // All client-visible keys use '/' so a disk scan and an
                        // editor overlay agree on the identity of the same file.
                        paths.push(if cfg!(windows) {
                            path.replace('\\', "/")
                        } else {
                            path.to_owned()
                        });
                    }
                    Err(e) => gaps.push(json!({"io":e.to_string()})),
                    _ => {}
                }
            }
            timings.insert("walk", start.elapsed().as_micros());
            read_start = Instant::now();
            let rows: Vec<_> = paths
                .into_par_iter()
                .map(|path| {
                    let full = root.join(&path);
                    let result = Stamp::read(&full).and_then(|stamp| {
                        if cfg!(unix)
                            && p["full_hash"] != true
                            && let Some(previous) = base
                            && previous.stamps.get(&path) == Some(&stamp)
                            && previous
                                .scanned
                                .duration_since(stamp.modified)
                                .is_ok_and(|age| age > Duration::from_secs(2))
                            && let Some(file) = previous.index.files.get(&path)
                        {
                            return Ok((stamp, file.clone()));
                        }
                        let data = std::fs::read(&full)?;
                        if Stamp::read(&full)? != stamp {
                            return Err(io::Error::other("file changed during scan"));
                        }
                        let file = parse(
                            &path,
                            &data,
                            base.and_then(|v| v.index.files.get(&path)),
                            layout.reviews(&path),
                            pool,
                        );
                        Ok((stamp, file))
                    });
                    (path, result)
                })
                .collect();
            let mut files = Map::new();
            for (path, row) in rows {
                match row {
                    Ok((stamp, f)) => {
                        stamps.insert(path.clone(), stamp);
                        files.insert(path, f);
                    }
                    Err(e) => gaps.push(json!({"path":path,"io":e.to_string()})),
                }
            }
            files
        };
        timings.insert("read_and_parse", read_start.elapsed().as_micros());
        let link_start = Instant::now();
        let io_clean = gaps.is_empty();
        let reused = io_clean
            && base.is_some_and(|previous| {
                previous.io_clean
                    && layout.restore_links(
                        &mut files,
                        &previous.index.files,
                        p.get("files").is_some(),
                        &settings,
                    )
            });
        let link_gaps = if reused {
            let carried = base.unwrap().link_gaps.clone();
            gaps.extend(carried.iter().cloned());
            carried
        } else {
            let before_link = gaps.len();
            layout.prepare(&root, &settings, &mut files, &mut gaps, pool)?;
            for (path, cause) in codalu_typescript::link_modules(&mut files) {
                gaps.push(json!({"path":path,"cause":cause}));
            }
            layout.link(&root, &mut files, &mut gaps);
            gaps[before_link..].to_vec()
        };
        timings.insert("link", link_start.elapsed().as_micros());
        let hash_start = Instant::now();
        let mut hasher = blake3::Hasher::new();
        hasher.update(json!([root, settings, gaps]).to_string().as_bytes());
        let file_ids = Self::file_ids(&files, base);
        hasher.update(file_ids.as_flattened());
        let id = hasher.finalize().to_hex().to_string();
        timings.insert("identity", hash_start.elapsed().as_micros());
        if let Some(previous) = base
            && previous.id == id
        {
            return Ok((
                id.clone(),
                Self {
                    id,
                    stamps,
                    scanned,
                    root,
                    settings,
                    index: previous.index.clone(),
                    io_clean,
                    link_gaps,
                    file_ids,
                    timings,
                    elapsed: start.elapsed().as_micros(),
                },
            ));
        }
        let index_start = Instant::now();
        let mut index = match base.filter(|s| s.io_clean && io_clean) {
            Some(previous) => previous.index.refresh(files, gaps, proto_cfg),
            None => View::build(
                files,
                gaps,
                settings["preserving_decorators"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(V::as_str)
                    .map(str::to_owned)
                    .collect(),
                proto_cfg,
            ),
        };
        timings.insert("index", index_start.elapsed().as_micros());
        timings.extend(&index.timings);
        index.checkout.clone_from(&root);
        index.qualified_config_names = settings["config_names"] == "qualified";
        index.idioms.clear();
        if let Some(items) = settings["idioms"].as_array() {
            for item in items {
                index.idioms.push((
                    string(item, "function")?.into(),
                    string(item, "member")?.into(),
                    item["argument"].as_u64().map(|n| n as usize),
                ));
            }
        }
        Ok((
            id.clone(),
            Self {
                id,
                stamps,
                scanned,
                root,
                settings,
                index: Arc::new(index),
                io_clean,
                link_gaps,
                file_ids,
                timings,
                elapsed: start.elapsed().as_micros(),
            },
        ))
    }
}

/// Private state of one worker. Equal content IDs share a snapshot and
/// have separate acquisition counts. Process exit drops all handles.
#[derive(Default)]
struct Server {
    views: Map<String, Snapshot>,
    handles: Map<String, usize>,
}
impl Server {
    /// Verify that a view still has an outstanding handle.
    ///
    /// Args:
    /// - `id`: Content ID issued by this worker.
    ///
    /// Returns:
    /// Borrowed snapshot, or an error for unknown and released IDs.
    fn get(&self, id: &str) -> Result<&Snapshot> {
        self.views
            .get(id)
            .ok_or_else(|| format!("unknown or released view {id}"))
    }
    /// Execute one command. Only open and view read checkout or dependency
    /// files. Each success acquires a handle. Release drops one. Queries
    /// leave the stored facts and handle counts unchanged.
    ///
    /// Args:
    /// - `method`: Worker method name.
    /// - `p`: Parameters for this method, excluding the JSON-RPC envelope.
    ///
    /// Returns:
    /// Payload with applicable gaps, including both versions for comparisons.
    /// Bad inputs, stale views and cross-checkout comparisons return errors.
    fn request(&mut self, method: &str, p: &V) -> Result<V> {
        if method == "open" || method == "view" {
            let base = if method == "view" {
                Some(self.get(string(p, "base")?)?)
            } else {
                None
            };
            let mut pool = Pool::new();
            if base.is_none() {
                for view in self.views.values() {
                    for (path, file) in &view.index.files {
                        pool.insert((dialect(path), file.hash.clone()), file.facts.clone());
                    }
                }
            }
            let (id, v) = Snapshot::read(p, base, &pool)?;
            let result = json!({"view":id,"files":v.index.files.len(),"units":v.index.defs.len(),"build_us":v.elapsed,"timings_us":v.timings,"coverage_gaps":v.index.gaps,"limits":LIMITS});
            *self.handles.entry(id.clone()).or_default() += 1;
            // The same immutable facts may now have fresher disk stamps.
            // A synthetic overlay must not replace an equivalent disk scan.
            if p.get("files").is_none() {
                self.views.insert(id, v);
            } else {
                self.views.entry(id).or_insert(v);
            }
            return Ok(result);
        }
        let id = p["view"]
            .as_str()
            .or_else(|| p["new"].as_str())
            .ok_or("missing view")?;
        if method == "release" {
            let count = self.handles.get_mut(id).ok_or("unknown view")?;
            *count -= 1;
            if *count == 0 {
                self.views.remove(id);
                self.handles.remove(id);
            }
            return Ok(json!({"released":id}));
        }
        let snap = self.get(id)?;
        let v = &snap.index;
        let old = p["old"].as_str().unwrap_or(id);
        let prev = self.get(old)?;
        if prev.root != snap.root {
            return Err("cross-checkout comparison".into());
        }
        let start = Instant::now();
        let target = || v.target(string(p, "target")?);
        let mut data = match method {
            "changes" => {
                string(p, "old")?;
                v.changes(&prev.index)
            }
            "stats" => {
                json!({"files":v.files.len(),"units":v.defs.len(),"build_us":snap.elapsed,"sites":v.files.values().map(|f|f.facts.sites.len()).sum::<usize>(),"obligations":v.obligation_count()})
            }
            "types" => json!({"types":v.bases.as_ref()}),
            "unit" => json!({"definition":v.describe(&target()?)}),
            "outline" => {
                let path = string(p, "path")?;
                let f = v.files.get(path).ok_or("unknown file")?;
                json!({"path":path,"content_hash":f.hash,"module":f.module,"units":f.facts.units,"python_exports":v.file_python_exports(path),"project":f.module.split_once("::").map(|p|p.0),"root_kind":if path.starts_with("@deps/") {"dependency"}else if f.is_test {"test"}else {"source"}})
            }
            "bindings" => {
                let name = p.get("target").map(|_| target()).transpose()?;
                let mut b = v.bindings(name.as_deref());
                let mut matches = v.protocol_matches(name.as_deref());
                if let Some(path) = p["path"].as_str() {
                    b.retain(|row| {
                        row["witnesses"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .any(|w| w["path"] == path || w["location"]["path"] == path)
                    });
                    matches.retain(|row| row["path"] == path);
                }
                json!({"obligations":b,"protocol_matches":matches})
            }
            "callees" => json!({"callees":v.callees(&target()?)}),
            "lint" => json!({"diagnostics":v.lint()}),
            "duck_types" => {
                let options = DuckTypeOptions {
                    path: p["path"].as_str(),
                    include_external: p["include_external"].as_bool().unwrap_or(true),
                    min_members: p["min_members"].as_u64().map_or(1, |n| n as usize),
                };
                v.duck_types(&options)
            }
            "impact" => {
                let names = p["targets"].as_array().ok_or("expected targets array")?;
                let mut sites = vec![];
                let mut bindings = vec![];
                let mut proto_matches = vec![];
                let mut counts = Map::new();
                let mut searched = BTreeSet::new();
                let mut emitted = BTreeSet::new();
                let mut emitted_matches = BTreeSet::new();
                for name in names {
                    let n = name.as_str().ok_or("invalid target")?;
                    let targets = [v, &prev.index]
                        .into_iter()
                        .filter_map(|index| match index.target(n) {
                            Ok(t) => Some(Ok(t)),
                            Err(e) if e.starts_with("unknown unit") => None,
                            Err(e) => Some(Err(e)),
                        })
                        .collect::<Result<BTreeSet<_>>>()?;
                    if targets.len() != 1 {
                        return Err(format!(
                            "unknown or ambiguous target {n}, supply its full name"
                        ));
                    }
                    let t = targets.into_iter().next().unwrap();
                    for (key, view) in [(id, v), (old, &prev.index)]
                        .into_iter()
                        .take(if old == id { 1 } else { 2 })
                    {
                        if !searched.insert((key, t.clone())) {
                            continue;
                        }
                        let other = if key == id { &prev.index } else { v };
                        for mut s in view.impact(&t, p["selectors"] == true, other) {
                            *counts
                                .entry(s["answer"].as_str().unwrap().to_owned())
                                .or_insert(0usize) += 1;
                            s["view"] = json!(key);
                            sites.push(s);
                        }
                        for mut b in view.bindings(Some(&t)) {
                            if !emitted.insert((
                                key,
                                b["implementation"].to_string(),
                                b["declaration"].to_string(),
                            )) {
                                continue;
                            }
                            b["view"] = json!(key);
                            bindings.push(b);
                        }
                        for mut m in view.protocol_matches(Some(&t)) {
                            if !emitted_matches.insert((
                                key,
                                m["provider"].to_string(),
                                m["protocol"].to_string(),
                            )) {
                                continue;
                            }
                            m["view"] = json!(key);
                            proto_matches.push(m);
                        }
                    }
                }
                let mut causes = Map::new();
                let mut owners = BTreeSet::new();
                for s in &mut sites {
                    let review = s["answer"] == "unknown" || s["answer"] == "reaches";
                    s["review"] = json!(review);
                    if s["answer"] == "unknown" {
                        *causes
                            .entry(s["reason"].as_str().unwrap_or_default())
                            .or_insert(0usize) += 1;
                    }
                    if review {
                        owners.insert(s["owner"].to_string());
                    }
                }
                let mut report = json!({"counts":counts,"unknown_causes":causes,
                                         "review_owners":owners.len()});
                // These arrays can contain thousands of nested locations. Move
                // them into the reply instead of serializing them a second time.
                report["sites"] = V::Array(sites);
                report["obligations"] = V::Array(bindings);
                report["protocol_matches"] = V::Array(proto_matches);
                report
            }
            _ => return Err("unknown method".into()),
        };
        data["view"] = json!(id);
        data["limits"] = json!(LIMITS);
        let mut gaps = v.gaps.clone();
        if method == "stats" {
            data["timings_us"] = json!(snap.timings);
        }
        if old != id {
            data["old"] = json!(old);
            for gap in &mut gaps {
                gap["view"] = json!(id);
            }
            gaps.extend(prev.index.gaps.iter().cloned().map(|mut gap| {
                gap["view"] = json!(old);
                gap
            }));
        }
        data["coverage_gaps"] = V::Array(gaps);
        data["query_us"] = json!(start.elapsed().as_micros());
        Ok(data)
    }
}
/// Run a one-shot command or a line-oriented stdio worker. Schema prints
/// the request schema. Serve reads stdin until EOF, flushing replies to
/// stdout. Other commands index the requested files and print JSON.
/// Indexing can read dependency directories outside the checkout. The first
/// command other than schema initializes the process-wide Rayon pool. It
/// uses at most eight threads unless RAYON_NUM_THREADS is set.
///
/// Args:
/// - `args`: Command-line arguments after the executable name.
///
/// Returns:
/// Success or a diagnostic for CLI, query or stream failures. In server
/// mode individual request failures produce error replies.
pub fn run(args: &[String]) -> Result<()> {
    if args == ["schema"] {
        println!(
            "{}",
            serde_json::to_string_pretty(&schemars::schema_for!(crate::protocol::Request)).unwrap()
        );
        return Ok(());
    }
    // Each parser thread can retain scratch space between files. On Calu's
    // sources, 24 threads cost about 15 MiB more than eight and save 80 ms.
    if std::env::var_os("RAYON_NUM_THREADS").is_none() {
        let available = std::thread::available_parallelism().map_or(1, usize::from);
        rayon::ThreadPoolBuilder::new()
            .num_threads(available.min(8))
            .build_global()
            .map_err(|e| format!("cannot start indexing threads: {e}"))?;
    }
    let mut server = Server::default();
    if args == ["serve"] {
        let mut out = io::stdout().lock();
        for line in io::stdin().lock().lines() {
            let line = line.map_err(|e| e.to_string())?;
            let request = serde_json::from_str::<V>(&line);
            let response = match request {
                Err(e) => {
                    json!({"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":e.to_string()}})
                }
                Ok(r) => {
                    let id = &r["id"];
                    let method = r["method"].as_str().unwrap_or("");
                    if r["jsonrpc"] != "2.0" || method.is_empty() {
                        json!({"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"invalid request"}})
                    } else {
                        let answer = crate::protocol::validate(&r)
                            .and_then(|()| server.request(method, &r["params"]));
                        if r.get("id").is_none() {
                            continue;
                        }
                        match answer {
                            Ok(data) => json!({"jsonrpc":"2.0","id":id,"result":data}),
                            Err(message) => {
                                json!({"jsonrpc":"2.0","id":id,"error":{"code":if message.starts_with("unknown variant"){-32601}else{-32602},"message":message}})
                            }
                        }
                    }
                }
            };
            writeln!(out, "{response}")
                .and_then(|_| out.flush())
                .map_err(|e| e.to_string())?;
        }
        return Ok(());
    }
    let (method,root,mut params) = match args {
        [m, r] if m == "lint" || m == "stats" || m == "duck_types" => (m.as_str(), r, json!({})),
        [m,r,t @ ..] if m=="impact" && !t.is_empty() => ("impact",r,json!({"targets":t})),
        [q,m,r] if q=="query" => (m.as_str(),r,json!({})),
        [q,m,r,p] if q=="query" => (m.as_str(),r,serde_json::from_str(p).map_err(|e|format!("{e}"))?),
        _=>return Err("expected serve, schema, stats ROOT, lint ROOT, impact ROOT TARGET... or query METHOD ROOT [JSON_PARAMS]".into())
    };
    if !params.is_object() {
        return Err("expected parameter object".into());
    }
    params["root"] = json!(root);
    let opened = server.request("open", &params)?;
    params["view"] = opened["view"].clone();
    if params.get("files").is_some() {
        params["base"] = opened["view"].clone();
        params["old"] = opened["view"].clone();
        params["view"] = server.request("view", &params)?["view"].clone();
    }
    let answer = server.request(method, &params)?;
    println!("{}", serde_json::to_string_pretty(&answer).unwrap());
    Ok(())
}
