//! Read-only checkout snapshots and the standalone JSON-RPC client interface.
mod dependencies;
use codalu_core::{
    Facts, digest,
    resolve::{File, View},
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

type Result<T> = std::result::Result<T, String>;
const LIMITS: &[&str] = &[
    "experimental tracking only",
    "dynamic names and generated code",
    "external callers",
    "unindexed dependencies and callbacks",
    "unchecked declarations",
    "partial flow, generic, structural and imported types",
    "unsupported languages and macros",
];

/// Extract Hydra targets and preserve a key path even when interpolation fails.
fn yaml(text: &str) -> Facts {
    fn visit(f: &mut Facts, v: &V, path: &str, text: &str, cursor: &mut usize) {
        if let Some(obj) = v.as_object() {
            for (k, x) in obj {
                let key = codalu_core::join(path, k);
                if k == "_target_" {
                    let target = x.as_str().unwrap_or("");
                    if target.is_empty() || target.contains("${") {
                        f.gaps.push(format!("unresolved target at {key}"));
                    }
                    let start = text[*cursor..].find(target).map_or(0, |i| *cursor + i);
                    let end = start + target.len();
                    *cursor = end;
                    let mut args = vec![key.clone()];
                    args.extend(obj.keys().filter(|n| !n.starts_with('_')).cloned());
                    f.site(0, start as u32, end as u32, "name_in_text", target, args);
                } else if obj.contains_key("_target_")
                    && x.as_str().is_some_and(|s| s.contains("${"))
                {
                    f.gaps.push(format!("interpolation at {key}"));
                }
                visit(f, x, &key, text, cursor);
            }
        } else if let Some(array) = v.as_array() {
            for (i, x) in array.iter().enumerate() {
                visit(f, x, &format!("{path}[{i}]"), text, cursor);
            }
        }
    }
    let mut f = Facts::new(text);
    match serde_yaml_ng::from_str(text) {
        Ok(v) => visit(&mut f, &v, "", text, &mut 0),
        Err(e) => return Facts::broken(text, e.to_string()),
    }
    f
}
fn supported(p: &Path) -> bool {
    matches!(
        p.extension().and_then(|e| e.to_str()),
        Some(
            "py" | "pyi"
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
        )
    )
}
fn module(p: &str) -> String {
    let n = p.rsplit_once('.').map_or(p, |x| x.0);
    n.strip_suffix("/__init__").unwrap_or(n).replace('/', ".")
}
type Pool = Map<(String, String), Arc<Facts>>;

/// Include declaration mode in the key. Parser and extractor versions are
/// fixed for the lifetime of this worker.
fn dialect(path: &str) -> String {
    if path.ends_with(".d.ts") || path.ends_with(".d.mts") || path.ends_with(".d.cts") {
        return format!("d.{}", path.rsplit('.').next().unwrap());
    }
    path.rsplit('.').next().unwrap_or("").to_owned()
}

/// Share only syntax, keeping module names and judgement scope local.
fn parse(path: &str, data: &[u8], old: Option<&File>, review: bool, pool: &Pool) -> File {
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
        return File {
            module: module(path),
            links: Map::new(),
            star_exports: Map::new(),
            review,
            facts: facts.clone(),
            hash,
        };
    }
    let facts = std::panic::catch_unwind(|| {
        if python {
            match codalu_python::decode(data) {
                Ok(s) => codalu_python::extract(&s, path.ends_with(".pyi")),
                Err(e) => Facts::broken(&String::from_utf8_lossy(data), format!("{e:?}")),
            }
        } else if let Ok(text) = std::str::from_utf8(data) {
            if path.ends_with(".yaml") || path.ends_with(".yml") {
                yaml(text)
            } else {
                codalu_typescript::extract(text, Path::new(path))
            }
        } else {
            Facts::broken(&String::from_utf8_lossy(data), "invalid UTF-8".into())
        }
    })
    .unwrap_or_else(|_| Facts::broken(&String::from_utf8_lossy(data), "parser panic".into()));
    File {
        module: module(path),
        links: Map::new(),
        star_exports: Map::new(),
        review,
        facts: Arc::new(facts),
        hash,
    }
}
/// A disk fingerprint. Overlay files never carry one, even if their paths exist.
#[derive(Clone, PartialEq)]
struct Stamp {
    length: u64,
    modified: SystemTime,
    #[cfg(unix)]
    identity: (u64, u64, i64, i64),
}
impl Stamp {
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
struct Snapshot {
    stamps: Map<String, Stamp>,
    scanned: SystemTime,
    root: PathBuf,
    settings: V,
    index: View,
    elapsed: u128,
}
fn string<'a>(p: &'a V, key: &str) -> Result<&'a str> {
    p[key]
        .as_str()
        .ok_or_else(|| format!("missing string {key}"))
}
fn selected(settings: &V, key: &str, path: &str) -> bool {
    settings[key].as_array().is_none_or(|a| {
        a.iter()
            .filter_map(V::as_str)
            .any(|s| Path::new(path).starts_with(s))
    })
}
impl Snapshot {
    /// Snapshot files from disk or patch an existing view entirely in memory.
    fn read(p: &V, base: Option<&Self>, pool: &Pool) -> Result<(String, Self)> {
        let start = Instant::now();
        let mut scanned = SystemTime::now();
        let mut stamps = Map::new();
        let (root, settings) = if let Some(v) = base {
            (v.root.clone(), v.settings.clone())
        } else {
            let path = Path::new(string(p, "root")?)
                .canonicalize()
                .map_err(|e| e.to_string())?;
            if !path.is_dir() {
                return Err("root must be a directory".into());
            }
            (
                path,
                json!({"analysis":p["analysis"],"judgement":p["judgement"],"search_roots":p["search_roots"],"source_roots":p["source_roots"],"idioms":p["idioms"],"packages":p["packages"]}),
            )
        };
        for k in ["analysis", "judgement", "search_roots", "source_roots"] {
            if !settings[k].is_null()
                && !settings[k]
                    .as_array()
                    .is_some_and(|a| a.iter().all(V::is_string))
            {
                return Err(format!("{k} must be a list of paths"));
            }
        }
        let mut gaps = vec![];
        if let Some(prefixes) = settings["analysis"].as_array() {
            for prefix in prefixes.iter().filter_map(V::as_str) {
                if Path::new(prefix)
                    .components()
                    .any(|c| !matches!(c, Component::Normal(_)))
                {
                    return Err(format!(
                        "analysis scope must be checkout-relative: {prefix}"
                    ));
                }
            }
        }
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
                    || path.starts_with("@deps/")
                    || path.split('/').any(|p| matches!(p, "" | ".git" | "."))
                    || !selected(&settings, "analysis", path)
                {
                    return Err(format!("invalid overlay path {path}"));
                }
                gaps.retain(|g| g["path"] != *path);
                stamps.remove(path);
                if value.is_null() {
                    files.remove(path);
                } else {
                    let data = value.as_str().ok_or("expected source or null")?.as_bytes();
                    let file = parse(
                        path,
                        data,
                        files.get(path),
                        selected(&settings, "judgement", path),
                        pool,
                    );
                    files.insert(path.clone(), file);
                }
            }
            files
        } else {
            let mut paths = vec![];
            let filter_root = root.clone();
            let only = settings["analysis"].clone();
            for entry in ignore::WalkBuilder::new(&root)
                .standard_filters(false)
                .follow_links(false)
                .filter_entry(move |e| {
                    let rel = e.path().strip_prefix(&filter_root).unwrap_or(e.path());
                    e.file_name() != ".git"
                        && only.as_array().is_none_or(|paths| {
                            paths
                                .iter()
                                .filter_map(V::as_str)
                                .any(|s| rel.starts_with(s) || Path::new(s).starts_with(rel))
                        })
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
                        if selected(&settings, "analysis", path) {
                            paths.push(path.to_string());
                        }
                    }
                    Err(e) => gaps.push(json!({"io":e.to_string()})),
                    _ => {}
                }
            }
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
                            selected(&settings, "judgement", &path),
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
        for (path, file) in &mut files {
            if let Some(short) = settings["source_roots"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(V::as_str)
                .filter_map(|root| Path::new(path).strip_prefix(root).ok()?.to_str())
                .min_by_key(|s| s.len())
            {
                file.module = module(short);
            }
        }
        dependencies::python(&mut files, &settings, &mut gaps, pool)?;
        codalu_typescript::link_modules(&mut files);
        let mut hasher = blake3::Hasher::new();
        hasher.update(json!([root, settings, gaps]).to_string().as_bytes());
        for (path, f) in &files {
            hasher
                .update(&(path.len() as u64).to_le_bytes())
                .update(path.as_bytes())
                .update(f.hash.as_bytes());
        }
        let id = hasher.finalize().to_hex().to_string();
        let mut index = match base {
            Some(previous) => previous.index.refresh(files, gaps),
            None => View::build(files, gaps),
        };
        index.idioms.clear();
        if !settings["packages"].is_null() {
            index.packages =
                serde_json::from_value(settings["packages"].clone()).map_err(|e| e.to_string())?;
        }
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
            id,
            Self {
                stamps,
                scanned,
                root,
                settings,
                index,
                elapsed: start.elapsed().as_micros(),
            },
        ))
    }
}

#[derive(Default)]
struct Server {
    views: Map<String, Snapshot>,
    handles: Map<String, usize>,
}
impl Server {
    fn get(&self, id: &str) -> Result<&Snapshot> {
        self.views
            .get(id)
            .ok_or_else(|| format!("unknown or released view {id}"))
    }
    /// Execute one request. No query can mutate the facts behind an existing handle.
    fn request(&mut self, method: &str, p: &V) -> Result<V> {
        if method == "scan" {
            // Scan installed sources in bounded batches without building a project view.
            let mut names = BTreeSet::new();
            let mut gaps = vec![];
            for (path, text) in p["files"].as_object().ok_or("expected sources")? {
                if !supported(Path::new(path)) {
                    return Err("unsupported package file".into());
                }
                let file = parse(
                    path,
                    text.as_str().ok_or("expected text")?.as_bytes(),
                    None,
                    false,
                    &Pool::new(),
                );
                for cause in &file.facts.gaps {
                    gaps.push(json!({"path":path,"cause":cause}));
                }
                for s in &file.facts.sites {
                    if s.kind == "lookup" {
                        names.insert(s.expr.to_string());
                    } else if matches!(s.kind, "call" | "read" | "write" | "delete" | "implicit")
                        && let Some((_, n)) = s.expr.rsplit_once('.')
                    {
                        names.insert(n.to_owned());
                    }
                }
            }
            return Ok(json!({"attributes":names,"coverage_gaps":gaps,"limits":LIMITS}));
        }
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
            let result = json!({"view":id,"files":v.index.files.len(),"units":v.index.defs.len(),"build_us":v.elapsed,"coverage_gaps":v.index.gaps,"limits":LIMITS});
            *self.handles.entry(id.clone()).or_default() += 1;
            self.views.entry(id).or_insert(v);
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
            "attributes" => {
                let names: BTreeSet<_> = v
                    .files
                    .values()
                    .flat_map(|f| &f.facts.sites)
                    .filter_map(|s| s.expr.rsplit_once('.').map(|(_, n)| n))
                    .collect();
                json!({"attributes":names})
            }
            "changes" => {
                string(p, "old")?;
                v.changes(&prev.index)
            }
            "stats" => {
                json!({"files":v.files.len(),"units":v.defs.len(),"build_us":snap.elapsed,"sites":v.files.values().map(|f|f.facts.sites.len()).sum::<usize>(),"obligations":v.obligations.len()})
            }
            "types" => json!({"types":v.bases.as_ref()}),
            "unit" => json!({"definition":v.describe(&target()?)}),
            "outline" => {
                let path = string(p, "path")?;
                let f = v.files.get(path).ok_or("unknown file")?;
                json!({"path":path,"content_hash":f.hash,"module":f.module,"units":f.facts.units})
            }
            "bindings" => {
                let name = p.get("target").map(|_| target()).transpose()?;
                let mut b = v.bindings(name.as_deref());
                if let Some(path) = p["path"].as_str() {
                    b.retain(|row| {
                        row["witnesses"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .any(|w| w["path"] == path || w["location"]["path"] == path)
                    });
                }
                json!({"obligations":b})
            }
            "callees" => json!({"callees":v.callees(&target()?)}),
            "lint" => json!({"diagnostics":v.lint()}),
            "impact" => {
                let names = p["targets"].as_array().ok_or("expected targets array")?;
                let mut sites = vec![];
                let mut bindings = vec![];
                let mut counts = Map::new();
                let mut searched = BTreeSet::new();
                let mut emitted = BTreeSet::new();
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
                        let hints: Vec<_> = p["type_hints"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter(|h| h["view"] == key)
                            .cloned()
                            .collect();
                        for mut s in view.impact(&t, p["selectors"] == true, other, &hints) {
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
                    }
                }
                for observation in p["observations"].as_array().into_iter().flatten() {
                    if observation["view"] != id {
                        return Err("observation belongs to a different view".into());
                    }
                    let observed = string(observation, "target")?;
                    if !names.iter().any(|n| {
                        n.as_str().and_then(|s| v.target(s).ok()).as_deref() == Some(observed)
                    }) {
                        continue;
                    }
                    let owner = v.target(string(observation, "owner")?)?;
                    let (path, _) = &v.defs[&owner];
                    if !v.files[path].review {
                        continue;
                    }
                    sites.push(json!({"view":id,"path":path,"content_hash":v.files[path].hash,"owner":owner,"target":observed,"answer":"reaches","kind":"trace","reason":"observed during a test run","line":observation["line"]}));
                    *counts.entry("reaches".into()).or_insert(0) += 1;
                }
                let mut causes = Map::new();
                let mut owners = BTreeSet::new();
                for s in &sites {
                    if s["answer"] == "unknown" {
                        *causes
                            .entry(s["reason"].as_str().unwrap_or_default())
                            .or_insert(0usize) += 1;
                    }
                    if s["answer"] == "unknown" || s["answer"] == "reaches" {
                        owners.insert(s["owner"].to_string());
                    }
                }
                json!({"sites":sites,"obligations":bindings,"counts":counts,
                       "unknown_causes":causes,"review_owners":owners.len()})
            }
            _ => return Err("unknown method".into()),
        };
        data["view"] = json!(id);
        data["limits"] = json!(LIMITS);
        data["coverage_gaps"] = json!(v.gaps);
        if method == "stats" {
            data["timings_us"] = json!(v.timings);
        }
        if old != id {
            data["old"] = json!(old);
            data["coverage_gaps"]
                .as_array_mut()
                .unwrap()
                .extend(prev.index.gaps.clone());
        }
        data["query_us"] = json!(start.elapsed().as_micros());
        Ok(data)
    }
}
/// Run a single CLI query or a line-delimited JSON-RPC session on stdin/stdout.
pub fn run(args: &[String]) -> Result<()> {
    if args == ["schema"] {
        println!(
            "{}",
            serde_json::to_string_pretty(&schemars::schema_for!(crate::protocol::Request)).unwrap()
        );
        return Ok(());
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
        [m,r] if m=="lint" || m=="stats" => (m.as_str(),r,json!({})),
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
