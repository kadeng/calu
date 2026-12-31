//! Manage content-addressed checkout snapshots for one-shot commands and `codalu serve`.
//!
//! Editors and reviewers often compare two versions of a checkout across edits
//! (for example, querying `A` and `C` after editing `A -> B -> C`). Each `open`
//! or `view` request returns a content-addressed view ID and acquires one
//! reference-counted handle; a snapshot stays resident until its last handle is
//! released. An overlay (`view` with `files`) replaces or deletes only the
//! supplied paths in memory, whereas a refresh (`view` without `files`) rescans
//! the checkout on disk. Queries run against the exact view(s) named by the
//! caller, including any recorded coverage gaps.
//!
//! Disk scans include hidden and `.gitignore`-ignored files and may read
//! configured Python dependency directories outside the checkout. They skip
//! `.git` entries, symlinks, and every directory below the root that has its own
//! `.git` entry (nested checkouts, worktrees, submodules). They read git's
//! administrative files to tell whose checkout a nested one is: a coverage gap
//! reports it unless it is a worktree of the scanned repository. The service never
//! writes project files or executes project code. It starts the type checkers that a
//! request names in `type_oracles` and keeps them running for later queries.
//! Commands other than `schema` and `protocol-version` initialize the process-wide
//! Rayon pool (respecting `RAYON_NUM_THREADS`, capped at 8 threads by default). Caught parser panics are
//! converted into coverage gaps, though
//! the default panic hook may still emit diagnostics to stderr.

mod config;
mod dependencies;
mod layout;
mod packages;
mod rust;
mod yaml;
use crate::protocol::TypeOracles;
use crate::type_oracle::{self, Question, Setup, TypeOracle};
use codalu_core::{
    Facts, digest,
    resolve::{DuckTypeOptions, File, Files, Meaning, ProtocolConfig, View},
};
use rayon::prelude::*;
use serde_json::{Value as V, json};
use std::{
    cell::RefCell,
    collections::{BTreeMap as Map, BTreeSet},
    io::{self, BufRead, Write},
    path::{Component, Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant, SystemTime},
};

/// Request error returned either as a JSON-RPC error message or a CLI diagnostic on stderr.
type Result<T> = std::result::Result<T, String>;
/// Type oracles by checkout root and setup, or why one can't be used.
type Oracles = Map<(PathBuf, Setup), Result<Box<dyn TypeOracle>>>;
/// Standing analysis caveats attached to every view and query reply, even when all files parse cleanly.
const LIMITS: &[&str] = &[
    "experimental tracking only",
    "dynamic names and generated code",
    "external callers",
    "unindexed dependencies and callbacks",
    "unchecked declarations",
    "partial flow, generic, structural and imported types",
    "unsupported languages and macros",
];

/// Decide whether a path has a supported source or configuration extension without opening it.
///
/// Args:
/// - `p`: Candidate file path.
///
/// Returns:
/// `true` for a case-sensitive extension handled by a source or config adapter
/// (`.rs`, `.kt`, `.kts`, `.java`, `.cs`, `.py`, `.pyi`, `.ts`, `.tsx`, `.js`, `.jsx`, `.mts`, `.cts`, `.mjs`,
/// `.cjs`, `.yaml`, `.yml`, `.json`, `.xml`, and those of C, C++ and CUDA).
fn supported(p: &Path) -> bool {
    if codalu_core::Language::from_path(&p.to_string_lossy()).is_c_family() {
        return true;
    }
    matches!(
        p.extension().and_then(|e| e.to_str()),
        Some(
            "rs" | "kt"
                | "java"
                | "cs"
                | "kts"
                | "py"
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
/// Say which code a file can use, if it is in a language that Codalu does not read.
///
/// Args:
/// - `p`: Candidate file path.
///
/// Returns:
/// The languages of that code, for the sources of the others that run on the same platform:
/// Scala and Groovy beside Java, and Visual Basic, F# and the pages of ASP.NET beside C#.
fn unread_caller_of(p: &Path) -> Option<&'static [codalu_core::Language]> {
    use codalu_core::Language::{CSharp, Java, Kotlin};
    match p.extension().and_then(|e| e.to_str())? {
        "scala" | "groovy" => Some(&[Kotlin, Java]),
        "vb" | "fs" | "razor" | "cshtml" => Some(&[CSharp]),
        _ => None,
    }
}
/// Derive the unprefixed module name for a file relative to its import root.
///
/// Configuration files live under `@config/<path>` so a config file such as
/// `app.yaml` cannot collide with a source module such as `app.py`. Rust files
/// follow crate module conventions (`codalu_rust::module`). A Kotlin, Java or C# file's
/// name lacks its package here, which only its text has; `packages::name_modules`
/// adds it. For Python and
/// JS/TS, the final extension is stripped, a trailing `/__init__` collapses to
/// its parent package directory, and `/` becomes `.`.
///
/// Args:
/// - `p`: Slash-separated path relative to the applicable import root.
///
/// Returns:
/// Provisional dotted module name (before any project prefix), or `@config/<path>`.
fn module(p: &str) -> String {
    if config::supported(p) {
        return format!("@config/{p}");
    }
    if p.ends_with(".rs") {
        return codalu_rust::module(p);
    }
    if p.ends_with(".kt") || p.ends_with(".kts") {
        return codalu_kotlin::module(p, "");
    }
    if p.ends_with(".java") {
        return codalu_java::module(p, "");
    }
    if p.ends_with(".cs") {
        return codalu_csharp::module(p, "");
    }
    if codalu_core::Language::from_path(p).is_c_family() {
        return codalu_cfamily::module(p);
    }
    let n = p.rsplit_once('.').map_or(p, |x| x.0);
    n.strip_suffix("/__init__").unwrap_or(n).replace('/', ".")
}
/// Cross-view cache of parsed syntax keyed by `(dialect, content_hash)`.
///
/// Only immutable syntax `Facts` are shared here: checkout-specific state
/// (`module`, `source_root`, `links`, `module_exports`, `default_export`,
/// `parent_modules`, `scoped_links`, `is_test`, `review`) lives on `File`
/// outside `Facts` so different paths or review scopes never bleed across views.
type Pool = Map<(String, String), Arc<Facts>>;

/// Identify TypeScript and JavaScript compiler configuration files whose raw
/// JSONC text must be preserved verbatim for `oxc_resolver` path-alias lookup.
///
/// Unlike ordinary `.json` config files (which go through `yaml::extract`),
/// `tsconfig.json` and `jsconfig.json` frequently contain JSONC comments and
/// trailing commas and are consumed directly by `codalu_typescript::link_modules`
/// via `Facts::raw_config`.
///
/// Args:
/// - `path`: Checkout-relative file path.
///
/// Returns:
/// `true` for filenames matching `tsconfig*.json`, `jsconfig*.json`, or `*.tsconfig.json`.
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

/// Compute the parser dialect key used alongside the content hash in [`Pool`].
///
/// Two files with identical bytes can parse into different `Facts` depending on
/// their filename: `tsconfig*.json` keeps raw JSONC in `Facts::raw_config`
/// instead of running YAML config extraction (so it gets `"tsconfig"` rather
/// than `"json"`), `package.json` and `package-lock.json` carry no
/// `Facts::raw_config` while other `.json` files do (so they get
/// `"package.json"`), and `.d.ts`/`.d.mts`/`.d.cts` declaration files use a
/// different TypeScript parse mode from `.ts`/`.mts`/`.cts` sources.
///
/// Args:
/// - `path`: File path with its extension.
///
/// Returns:
/// Dialect cache key (`"tsconfig"`, `"package.json"`, `"d.ts"`/`"d.mts"`/`"d.cts"`, or the final extension).
fn dialect(path: &str) -> String {
    if is_ts_config(path) {
        return "tsconfig".into();
    }
    if is_package_manifest(path) {
        return "package.json".into();
    }
    if path.ends_with(".d.ts") || path.ends_with(".d.mts") || path.ends_with(".d.cts") {
        return format!("d.{}", path.rsplit('.').next().unwrap());
    }
    path.rsplit('.').next().unwrap_or("").to_owned()
}

/// Build raw-config-only [`Facts`] for TypeScript/JavaScript configuration files
/// so `oxc_resolver` receives JSONC text verbatim without YAML extraction gaps.
///
/// Args:
/// - `text`: Decoded UTF-8 JSONC configuration text.
///
/// Returns:
/// [`Facts`] carrying `raw_config = Some(text)` and finalized unit hashes.
fn tsconfig_facts(text: &str) -> Facts {
    let mut facts = Facts::new(text);
    facts.raw_config = Some(text.to_owned());
    facts.ts_config = true;
    facts.finish(text)
}

/// Check whether `path` is a `package.json` or `package-lock.json` manifest.
///
/// [`parse`] keeps no raw text for these files, so `oxc_resolver` never sees
/// them, not even when a tsconfig extends one.
///
/// Args:
/// - `path`: Checkout-relative path.
///
/// Returns:
/// `true` when the filename is `package.json` or `package-lock.json`.
fn is_package_manifest(path: &str) -> bool {
    matches!(
        Path::new(path).file_name().and_then(|n| n.to_str()),
        Some("package.json" | "package-lock.json")
    )
}

/// Build fallback [`Facts`] after a decode error or parser panic, preserving
/// qualified configuration names via [`config::broken`] when `path` is a
/// non-tsconfig configuration file.
///
/// Args:
/// - `path`: Checkout-relative file path.
/// - `data`: Raw file bytes.
/// - `reason`: Coverage gap diagnostic message.
///
/// Returns:
/// Fallback [`Facts`] containing uncertain sites and `reason` in `gaps`.
fn broken_for(path: &str, data: &[u8], reason: String) -> Facts {
    let lossy = String::from_utf8_lossy(data);
    if config::supported(path) && !is_ts_config(path) {
        config::broken(&lossy, reason)
    } else {
        Facts::broken(&lossy, reason)
    }
}

/// Strip `//` line comments, `/* ... */` block comments, and trailing commas
/// before `]` or `}` from a JSONC `tsconfig.json` buffer so `serde_json` can
/// inspect `"extends"` and `"references"`.
///
/// Args:
/// - `raw`: Raw JSONC configuration text.
///
/// Returns:
/// Normalized JSON text preserving string literals.
fn jsonc_to_json(raw: &str) -> String {
    let bytes = raw.as_bytes();
    let mut out = String::with_capacity(raw.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'"' => {
                let start = i;
                i += 1;
                while i < bytes.len() {
                    if bytes[i] == b'\\' {
                        i = (i + 2).min(bytes.len());
                    } else if bytes[i] == b'"' {
                        i += 1;
                        break;
                    } else {
                        i += 1;
                    }
                }
                out.push_str(&raw[start..i]);
            }
            b'/' if i + 1 < bytes.len() && bytes[i + 1] == b'/' => {
                i += 2;
                while i < bytes.len() && bytes[i] != b'\n' {
                    i += 1;
                }
            }
            b'/' if i + 1 < bytes.len() && bytes[i + 1] == b'*' => {
                i += 2;
                while i + 1 < bytes.len() && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                    i += 1;
                }
                i = (i + 2).min(bytes.len());
            }
            b',' => {
                let mut j = i + 1;
                while j < bytes.len() {
                    if bytes[j].is_ascii_whitespace() {
                        j += 1;
                    } else if j + 1 < bytes.len() && bytes[j] == b'/' && bytes[j + 1] == b'/' {
                        j += 2;
                        while j < bytes.len() && bytes[j] != b'\n' {
                            j += 1;
                        }
                    } else if j + 1 < bytes.len() && bytes[j] == b'/' && bytes[j + 1] == b'*' {
                        j += 2;
                        while j + 1 < bytes.len() && !(bytes[j] == b'*' && bytes[j + 1] == b'/') {
                            j += 1;
                        }
                        j = (j + 2).min(bytes.len());
                    } else {
                        break;
                    }
                }
                if j < bytes.len() && matches!(bytes[j], b']' | b'}') {
                    i += 1;
                } else {
                    out.push(',');
                    i += 1;
                }
            }
            _ => {
                let ch = raw[i..].chars().next().unwrap();
                out.push(ch);
                i += ch.len_utf8();
            }
        }
    }
    out
}

/// Resolve a relative `tsconfig.json` `extends` or `references` entry against
/// `dir` inside `files` without reading disk.
///
/// Args:
/// - `files`: Indexed snapshot files.
/// - `dir`: Directory containing the referencing config file.
/// - `spec`: Relative path or extensionless JSON reference (for example `"./base"`).
/// - `allow_bare_dir`: When `true` (for `"references"`), allow bare subdirectory names
///   like `"sub"` resolving to `sub/tsconfig.json`.
///
/// Returns:
/// Matching `.json` key in `files`, if present.
fn resolve_ts_config_target(
    files: &Files,
    dir: &Path,
    spec: &str,
    allow_bare_dir: bool,
) -> Option<String> {
    if !allow_bare_dir && !spec.starts_with('.') && !spec.contains('/') {
        return None;
    }
    let mut candidates = vec![spec.to_owned()];
    if !spec.ends_with(".json") {
        candidates.push(format!("{spec}.json"));
        candidates.push(format!("{spec}/tsconfig.json"));
    }
    candidates.into_iter().find_map(|cand| {
        let key = codalu_core::resolve::indexed_path(Path::new(""), dir, &cand)?;
        (key.ends_with(".json") && files.contains_key(&key)).then_some(key)
    })
}

/// Discover the `.json` files (including `tsconfig*`/`jsconfig*` files)
/// transitively referenced via `"extends"` or `"references"` from any config
/// that [`is_ts_config`] accepts in `files`.
///
/// Args:
/// - `files`: Indexed snapshot files.
///
/// Returns:
/// Set of checkout-relative `.json` paths reachable from TS/JS config roots.
/// It is empty when `files` has no JavaScript or TypeScript source file.
fn ts_extended_configs(files: &Files) -> BTreeSet<String> {
    let mut extended = BTreeSet::new();
    if !files.values().any(|f| f.language.is_js_ts()) {
        return extended;
    }
    let mut queue: Vec<String> = files.keys().filter(|p| is_ts_config(p)).cloned().collect();
    while let Some(cfg_path) = queue.pop() {
        let Some(raw) = files
            .get(&cfg_path)
            .and_then(|f| f.facts.raw_config.as_deref())
        else {
            continue;
        };
        let Ok(parsed) = serde_json::from_str::<V>(&jsonc_to_json(raw)) else {
            continue;
        };
        let dir = Path::new(&cfg_path).parent().unwrap_or(Path::new(""));
        let mut specs: Vec<(&str, bool)> = Vec::new();
        match &parsed["extends"] {
            V::String(s) => specs.push((s.as_str(), false)),
            V::Array(items) => {
                specs.extend(items.iter().filter_map(V::as_str).map(|s| (s, false)));
            }
            _ => {}
        }
        if let Some(refs) = parsed["references"].as_array() {
            specs.extend(
                refs.iter()
                    .filter_map(|r| r["path"].as_str())
                    .map(|s| (s, true)),
            );
        }
        for (spec, allow_bare_dir) in specs {
            if let Some(target) = resolve_ts_config_target(files, dir, spec, allow_bare_dir)
                && extended.insert(target.clone())
                && !is_ts_config(&target)
            {
                queue.push(target);
            }
        }
    }
    extended
}

/// Promote `.json` files referenced by `tsconfig.json` `extends`/`references`
/// to raw JSONC tsconfig [`Facts`] (suppressing YAML JSONC parse gaps), and
/// restore YAML config extraction if a later overlay drops the reference.
///
/// Only files whose raw text [`parse`] kept are promoted. A referenced package
/// manifest or `.json` file above 512 KiB stays as it is, without a gap from here.
///
/// Uses the explicit `Facts::ts_config` flag so ordinary `.json` files (such as
/// `{"port": 8080}` with no dotted sites) are never re-parsed or evicted from
/// `Arc` sharing across overlays.
///
/// Args:
/// - `files`: Snapshot files updated in place before link reuse and `link_modules`.
fn reconcile_ts_configs(files: &mut Files) {
    let extended = ts_extended_configs(files);
    for (path, file) in files.iter_mut() {
        if !path.ends_with(".json") || is_ts_config(path) {
            continue;
        }
        if extended.contains(path) {
            if !file.facts.ts_config
                && let Some(raw) = &file.facts.raw_config
            {
                Arc::make_mut(file).facts = Arc::new(tsconfig_facts(raw));
            }
        } else if file.facts.ts_config
            && let Some(raw) = file.facts.raw_config.clone()
        {
            let mut facts = yaml::extract(&raw);
            if !is_package_manifest(path) {
                facts.raw_config = Some(raw);
            }
            Arc::make_mut(file).facts = Arc::new(facts);
        }
    }
}

/// Extract the filesystem path associated with a directory-walk [`ignore::Error`],
/// if the error reports one.
///
/// Args:
/// - `err`: Error yielded by `ignore::WalkBuilder`.
///
/// Returns:
/// Borrowed path referenced by `err`, or `None` if unavailable.
fn walk_error_path(err: &ignore::Error) -> Option<&Path> {
    match err {
        ignore::Error::WithPath { path, .. } => Some(path.as_path()),
        ignore::Error::WithDepth { err, .. } | ignore::Error::WithLineNumber { err, .. } => {
            walk_error_path(err)
        }
        ignore::Error::Loop { child, .. } => Some(child.as_path()),
        ignore::Error::Partial(errs) => errs.iter().find_map(walk_error_path),
        _ => None,
    }
}

/// Find the git directory of a checkout's working tree.
///
/// Args:
/// - `checkout`: Directory with a `.git` entry: a directory, or a file with a
///   `gitdir:` line, as in a linked worktree or a submodule.
///
/// Returns:
/// Canonical path of the git directory, or `None` when `.git` names no readable
/// directory.
fn git_dir(checkout: &Path) -> Option<PathBuf> {
    let entry = checkout.join(".git");
    let dir = if entry.is_file() {
        let text = std::fs::read_to_string(&entry).ok()?;
        checkout.join(text.strip_prefix("gitdir:")?.trim())
    } else {
        entry
    };
    dir.canonicalize().ok().filter(|d| d.is_dir())
}

/// Find the git directory that all worktrees of one repository share.
///
/// Git names it in the file `commondir` of a linked worktree's git directory.
/// Every other git directory, also that of a submodule, is its own.
///
/// Args:
/// - `git_dir`: Canonical git directory of one checkout.
///
/// Returns:
/// Canonical path of the shared directory, or `None` when `commondir` cannot be
/// read or leads nowhere.
fn common_git_dir(git_dir: &Path) -> Option<PathBuf> {
    match std::fs::read_to_string(git_dir.join("commondir")) {
        Ok(text) => git_dir.join(text.trim()).canonicalize().ok(),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Some(git_dir.to_owned()),
        Err(_) => None,
    }
}

/// Find the repository whose files a scan of `root` reads.
///
/// Args:
/// - `root`: Opened directory: the top of a checkout or a directory below it.
///
/// Returns:
/// The repository's common git directory. `None` when `root` is in no checkout, or
/// when the git directory has no `index`: such a repository, for example a bare one
/// with its worktrees below `root`, has no files checked out at `root` itself.
fn scanned_repository(root: &Path) -> Option<PathBuf> {
    let checkout = root.ancestors().find(|d| d.join(".git").exists())?;
    let dir = git_dir(checkout).filter(|d| d.join("index").is_file())?;
    common_git_dir(&dir)
}

/// Decode and extract syntax `Facts` from raw bytes without opening `path`.
///
/// Reuse tiers:
/// 1. If `old` is provided and has the same content digest, returns `old.clone()`
///    whole (including `module`, `links`, `is_test`, and `review`). Callers must
///    therefore pass `old` only for the same path under unchanged settings.
/// 2. Otherwise, if [`Pool`] already holds `(dialect(path), hash)`, reuses its
///    `Arc<Facts>` inside a fresh `File`.
/// 3. Otherwise decodes (stripping an optional leading UTF-8 BOM for non-Python
///    files and using PEP 263 decoding for Python) and parses inside
///    `panic::catch_unwind`. Decoding errors, syntax errors, and caught parser
///    panics fall back to [`config::broken`] for non-tsconfig configuration files
///    and `Facts::broken` otherwise. Syntax errors in C, C++ and CUDA are an
///    exception: the file keeps the facts that could be extracted, without a gap.
///    The global panic hook is not suppressed here, so caught panics may still
///    print to stderr.
///
/// The text of a config that [`is_ts_config`] accepts is stored without parsing
/// it, so its syntax errors are not found here;
/// `codalu_typescript::link_modules` reports them. Other `.json` files also keep
/// their raw text (`Facts::raw_config`) for a tsconfig that extends them, except
/// package manifests and files above 512 KiB.
///
/// Args:
/// - `path`: Path used to select the adapter, dialect, and provisional module name.
/// - `data`: Exact raw file bytes.
/// - `old`: Prior `File` at the same path under identical settings, if available.
/// - `review`: Whether this file is in judgement scope.
/// - `pool`: Cross-view syntax cache keyed by `(dialect, hash)`.
///
/// Returns:
/// Indexed `File` with its BLAKE3 content digest and any parse or decode gaps.
fn parse(path: &str, data: &[u8], old: Option<&Arc<File>>, review: bool, pool: &Pool) -> Arc<File> {
    let hash = digest(data);
    if let Some(old) = old
        && old.hash == hash
    {
        return old.clone();
    }
    let language = codalu_core::Language::from_path(path);
    if !pool.is_empty()
        && let Some(facts) = pool.get(&(dialect(path), hash.clone()))
    {
        return Arc::new(File {
            module: module(path),
            language,
            source_root: String::new(),
            links: Map::new(),
            module_exports: Map::new(),
            default_export: None,
            parent_modules: Vec::new(),
            namespaces: Vec::new(),
            scoped_links: Map::new(),
            is_test: false,
            review,
            facts: facts.clone(),
            hash,
        });
    }
    let facts = std::panic::catch_unwind(|| {
        if language.is_python() {
            match codalu_python::decode(data) {
                Ok(s) => codalu_python::extract(&s, path.ends_with(".pyi")),
                Err(e) => Facts::broken(&String::from_utf8_lossy(data), format!("{e:?}")),
            }
        } else if let Ok(text) =
            std::str::from_utf8(data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data))
        {
            if language.is_rust() {
                codalu_rust::extract(text)
            } else if language.is_kotlin() {
                codalu_kotlin::extract(text, path.ends_with(".kts"))
            } else if language == codalu_core::Language::Java {
                codalu_java::extract(text)
            } else if language == codalu_core::Language::CSharp {
                codalu_csharp::extract(text)
            } else if language.is_c_family() {
                codalu_cfamily::extract(text, path)
            } else if path.ends_with(".xml") {
                config::xml(text)
            } else if is_ts_config(path) {
                // Keep raw JSONC verbatim for `oxc_resolver`; `yaml::extract` rejects JSONC
                // comments/trailing commas and does not populate `raw_config`.
                tsconfig_facts(text)
            } else if config::supported(path) {
                let mut facts = yaml::extract(text);
                if path.ends_with(".json") && text.len() <= 512 * 1024 && !is_package_manifest(path)
                {
                    facts.raw_config = Some(text.to_owned());
                }
                facts
            } else {
                codalu_typescript::extract(text, Path::new(path))
            }
        } else {
            broken_for(path, data, "invalid UTF-8".into())
        }
    })
    .unwrap_or_else(|_| broken_for(path, data, "parser panic".into()));
    Arc::new(File {
        module: module(path),
        language,
        source_root: String::new(),
        links: Map::new(),
        module_exports: Map::new(),
        default_export: None,
        parent_modules: Vec::new(),
        namespaces: Vec::new(),
        scoped_links: Map::new(),
        is_test: false,
        review,
        facts: Arc::new(facts),
        hash,
    })
}
/// On-disk metadata fingerprint used to skip rereading unchanged files during
/// a Unix disk refresh.
///
/// Overlay-edited paths have their `Stamp` removed so a later disk refresh
/// always rereads them from disk instead of mistaking the pre-overlay stamp as
/// matching the in-memory edit.
#[derive(Clone, PartialEq)]
struct Stamp {
    /// File length in bytes.
    length: u64,
    /// Last modification timestamp (`mtime`).
    modified: SystemTime,
    /// Unix `(dev, ino, ctime, ctime_nsec)` tuple to catch atomic replaces and inode reuse.
    #[cfg(unix)]
    identity: (u64, u64, i64, i64),
}
impl Stamp {
    /// Capture a file's disk fingerprint via `lstat` (`symlink_metadata`),
    /// refusing symlinks and non-regular files.
    ///
    /// Args:
    /// - `path`: Disk path expected to refer to a regular file.
    ///
    /// Returns:
    /// Metadata fingerprint, or an I/O error if metadata cannot be read or the
    /// path is no longer a regular file.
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
/// Immutable view plus the checkout metadata, settings, and disk observations
/// required to derive subsequent refreshes and overlays.
///
/// `id` is content-addressed over `(root, settings, gaps, file_ids)`, not per
/// acquisition: two scans of identical content share the same `id` even if
/// their disk `stamps` and `timings` differ.
struct Snapshot {
    /// Disk fingerprints for unmodified checkout files (absent for overlay-edited paths).
    stamps: Map<String, Stamp>,
    /// Wall-clock time when the underlying disk scan began (inherited by overlays).
    scanned: SystemTime,
    /// Canonical checkout root directory.
    root: PathBuf,
    /// Normalized JSON settings object used to build this snapshot.
    settings: V,
    /// Content-addressed BLAKE3 hex view ID.
    id: String,
    /// Resolved semantic index shared across identical snapshots.
    index: Arc<View>,
    /// `true` when the directory walk and all checkout file reads had no I/O errors.
    ///
    /// Tracked separately from `link_gaps` so standing missing-dependency or
    /// link gaps do not disable `restore_links` or incremental `View::refresh`
    /// on body-only edits.
    io_clean: bool,
    /// Directory-walk and file-read coverage gaps (I/O failures, skipped symlinks,
    /// and non-UTF8 filenames) inherited by overlays unless overwritten.
    scan_gaps: Vec<V>,
    /// Files that Codalu does not read and that may use code it reads ([`unread_caller_of`]). Each
    /// is a coverage gap as long as the snapshot has a file of such a language.
    unread: Vec<String>,
    /// Link and dependency coverage gaps for this snapshot's module graph,
    /// carried forward unchanged whenever `restore_links` reuses prior links.
    link_gaps: Vec<V>,
    /// Per-file BLAKE3 digests of `(path_len, path, content_hash)` in `index.files` order.
    file_ids: Vec<[u8; 32]>,
    /// Per-stage build durations in microseconds (`walk`, `read_and_parse`, `link`, `identity`, `index`, plus `View` timings).
    timings: Map<&'static str, u128>,
    /// Total wall-clock time spent constructing this snapshot, in microseconds.
    elapsed: u128,
}
/// Extract a required string field from a JSON parameter object.
///
/// Args:
/// - `p`: JSON object containing request or setting parameters.
/// - `key`: Required string field name.
///
/// Returns:
/// Borrowed string slice, or an error naming the missing or non-string field.
fn string<'a>(p: &'a V, key: &str) -> Result<&'a str> {
    p[key]
        .as_str()
        .ok_or_else(|| format!("missing string {key}"))
}
/// Parse optional `declared_bindings` and `excluded_bindings` arrays from view settings.
///
/// Args:
/// - `settings`: View settings JSON object.
///
/// Returns:
/// [`ProtocolConfig`] with `(provider, protocol)` pairs, or an error if an
/// array entry lacks a string `provider` or `protocol`.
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
    /// Compute one length-prefixed BLAKE3 digest per `(path, content_hash)` in
    /// sorted path order for the view identity hash.
    ///
    /// When `base` is provided, unchanged `Arc`-shared files at aligned path
    /// positions reuse their precomputed 32-byte digest directly instead of
    /// rehashing. Renaming a file changes its digest even when the bytes match.
    ///
    /// Args:
    /// - `files`: Linked checkout and `@deps/` files in sorted map order.
    /// - `base`: Optional prior snapshot whose per-file digests may be reused.
    ///
    /// Returns:
    /// Vector of 32-byte digests aligned with `files`.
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

    /// Open a checkout from disk, refresh an existing view from disk, or apply
    /// an in-memory file overlay onto `base` without mutating `base`.
    ///
    /// - **Disk scan** (`base` is `None`, or `p` has no `"files"` key): walks
    ///   `root` including hidden and `.gitignore`-ignored files, skipping `.git`
    ///   entries, symlinks, and every directory below `root` that has its own
    ///   `.git` entry (nested checkouts, worktrees, submodules). Skipped symlinks
    ///   to directories or supported files are recorded as gaps. So is a skipped
    ///   nested checkout, unless it is a worktree of the scanned repository
    ///   ([`scanned_repository`]) or the settings exclude it. On Unix with
    ///   `full_hash != true`, files whose
    ///   [`Stamp`] matches `base` and whose `mtime` was already more than 2
    ///   seconds older than `base.scanned` skip rereading; all other files are
    ///   read and bracketed with `Stamp::read` to catch concurrent edits.
    /// - **Overlay** (`base` is `Some` and `p` has a `"files"` object): updates
    ///   or deletes only the specified checkout-relative paths in memory,
    ///   validating each path against [`layout::Layout::includes`] and dropping
    ///   its cached disk `Stamp`.
    /// - With a `base`, the root and the settings come from `base`, except that
    ///   `declared_bindings` and `excluded_bindings` in `p` replace the inherited
    ///   lists (`null` clears a list).
    /// - Both paths may read configured Python `search_roots` outside the
    ///   checkout when full linking runs. No project files are written and no
    ///   project code is executed.
    ///
    /// Args:
    /// - `p`: `open` or `view` parameter object. Omit `"files"` for a disk refresh.
    /// - `base`: Prior snapshot for `view`, or `None` for a fresh `open`.
    /// - `pool`: Cross-view syntax cache used to avoid reparsing identical bytes.
    ///
    /// Returns:
    /// `(view_id, Snapshot)` on success. Invalid roots, settings, or overlay
    /// paths fail the request; per-file read, stat, parse, and link failures
    /// are recorded as coverage gaps on the snapshot.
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
        let (mut files, scan_gaps, mut unread) = if let Some(overlay) =
            p.get("files").filter(|v| !v.is_null() && base.is_some())
        {
            let previous = base.ok_or("overlay requires base")?;
            let mut files = previous.index.files.clone();
            stamps = previous.stamps.clone();
            scanned = previous.scanned;
            let mut scan_gaps = previous.scan_gaps.clone();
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
                scan_gaps.retain(|g| g["path"] != *path);
                // Drop any disk stamp so a later disk refresh rereads this path
                // instead of mistaking the pre-overlay disk stamp for the overlay text.
                stamps.remove(path);
                if value.is_null() {
                    files.remove(path);
                } else {
                    let data = value.as_str().ok_or("expected source or null")?.as_bytes();
                    let file = parse(path, data, files.get(path), layout.reviews(path), pool);
                    files.insert(path.clone(), file);
                }
            }
            gaps = scan_gaps.clone();
            (files, scan_gaps, previous.unread.clone())
        } else {
            let mut paths = vec![];
            let mut unread = vec![];
            let filter_root = root.clone();
            let filter = layout.clone();
            let skipped_checkouts = Arc::new(Mutex::new(vec![]));
            let skipped = skipped_checkouts.clone();
            let repository = scanned_repository(&root);
            for entry in ignore::WalkBuilder::new(&root)
                .standard_filters(false)
                .follow_links(false)
                .filter_entry(move |e| {
                    let rel = e.path().strip_prefix(&filter_root).unwrap_or(e.path());
                    let is_dir = e.file_type().is_some_and(|t| t.is_dir());
                    if e.file_name() == ".git"
                        || !filter
                            .includes(rel, is_dir || e.file_type().is_some_and(|t| t.is_symlink()))
                    {
                        return false;
                    }
                    let is_nested_checkout = e.depth() > 0
                        && is_dir
                        && std::fs::symlink_metadata(e.path().join(".git")).is_ok();
                    // Another worktree of the scanned repository repeats its files. The
                    // code of any other repository is read nowhere else.
                    if is_nested_checkout
                        && (repository.is_none()
                            || git_dir(e.path()).and_then(|d| common_git_dir(&d)) != repository)
                    {
                        let path = rel.to_string_lossy().replace('\\', "/");
                        skipped
                            .lock()
                            .unwrap()
                            .push(json!({"path": path, "cause": "nested checkout skipped"}));
                    }
                    !is_nested_checkout
                })
                .build()
            {
                match entry {
                    Ok(e) if e.depth() > 0 && e.path_is_symlink() => {
                        let is_dir_or_untyped = std::fs::metadata(e.path())
                            .map_or_else(|_| e.path().extension().is_none(), |m| m.is_dir());
                        if supported(e.path()) || is_dir_or_untyped {
                            let rel = e
                                .path()
                                .strip_prefix(&root)
                                .unwrap_or(e.path())
                                .to_string_lossy()
                                .replace('\\', "/");
                            gaps.push(json!({"path": rel, "cause": "symlink skipped"}));
                        }
                    }
                    Ok(e)
                        if e.file_type().is_some_and(|t| t.is_file())
                            && unread_caller_of(e.path()).is_some() =>
                    {
                        let rel = e.path().strip_prefix(&root).unwrap();
                        unread.push(rel.to_string_lossy().replace('\\', "/"));
                    }
                    Ok(e) if e.file_type().is_some_and(|t| t.is_file()) && supported(e.path()) => {
                        let rel = e.path().strip_prefix(&root).unwrap();
                        let Some(path) = rel.to_str() else {
                            let display = rel.to_string_lossy().replace('\\', "/");
                            gaps.push(json!({"path": display, "cause": "non-UTF8 path"}));
                            continue;
                        };
                        // All client-visible keys use '/' so a disk scan and an
                        // editor overlay agree on the identity of the same file.
                        paths.push(if cfg!(windows) {
                            path.replace('\\', "/")
                        } else {
                            path.to_owned()
                        });
                    }
                    Err(e) => {
                        let path = walk_error_path(&e)
                            .map(|p| {
                                p.strip_prefix(&root)
                                    .unwrap_or(p)
                                    .to_string_lossy()
                                    .replace('\\', "/")
                            })
                            .unwrap_or_default();
                        gaps.push(json!({"path": path, "io": e.to_string()}));
                    }
                    _ => {}
                }
            }
            gaps.append(&mut skipped_checkouts.lock().unwrap());
            timings.insert("walk", start.elapsed().as_micros());
            read_start = Instant::now();
            let rows: Vec<_> = paths
                .into_par_iter()
                .map(|path| {
                    let full = root.join(&path);
                    let result = Stamp::read(&full).and_then(|stamp| {
                        // Trust a matching Unix stamp only once `mtime` is safely older than
                        // the previous scan (>2 s) so same-tick / coarse-granularity edits of
                        // equal length are still reread and rehashed. Non-Unix lacks inode/ctime
                        // identity in `Stamp` and always rereads.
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
                        // Re-stat after reading to catch concurrent edits or a symlink swap
                        // during `fs::read`; caching a mismatched stamp would poison later refreshes.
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
            let scan_gaps = gaps.clone();
            (files, scan_gaps, unread)
        };
        reconcile_ts_configs(&mut files);
        timings.insert("read_and_parse", read_start.elapsed().as_micros());
        let link_start = Instant::now();
        // Only actual I/O errors invalidate incremental link reuse and `View::refresh`;
        // standing deterministic scan gaps (such as skipped symlinks or non-UTF8 paths)
        // are carried in `scan_gaps` without disabling incremental updates.
        unread.sort_unstable();
        gaps.extend(unread.iter().filter_map(|p| {
            let used = unread_caller_of(Path::new(p))?;
            let cause = "in a language Codalu does not read, and may use the code of this project";
            let is_gap = files.values().any(|f| used.contains(&f.language));
            is_gap.then(|| json!({"path":p,"cause":cause}))
        }));
        let io_clean = !gaps.iter().any(|g| g.get("io").is_some());
        let reused = io_clean
            && base.is_some_and(|previous| {
                previous.io_clean
                    && layout.restore_links(
                        &mut files,
                        &previous.index.files,
                        p.get("files").is_some_and(|v| !v.is_null()),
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
                    scan_gaps,
                    unread,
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
                scan_gaps,
                unread,
                link_gaps,
                file_ids,
                timings,
                elapsed: start.elapsed().as_micros(),
            },
        ))
    }
}

/// Read the parameter `type_oracles` of a request.
///
/// Args:
/// - `params`: The request's parameters.
///
/// Returns:
/// The programs; none if the parameter is missing. An error if it can't be read.
fn type_oracles(params: &V) -> Result<TypeOracles> {
    match params.get("type_oracles") {
        None | Some(V::Null) => Ok(TypeOracles::default()),
        Some(given) => serde_json::from_value(given.clone()).map_err(|e| e.to_string()),
    }
}

/// Resident state of one worker instance.
///
/// Snapshots with identical content IDs share one entry in `views` and are
/// reference-counted via `handles`. Dropping the `Server` (or process exit)
/// releases all resident snapshots.
#[derive(Default)]
struct Server {
    /// Live snapshots keyed by content-addressed view ID.
    views: Map<String, Snapshot>,
    /// Outstanding reference count per live view ID.
    handles: Map<String, usize>,
    /// The type oracles started so far. They run until the server ends.
    oracles: RefCell<Oracles>,
}
impl Server {
    /// Decide the `unknown` sites of one target with what a type oracle says (`View::settle`).
    ///
    /// Starts the program on first use and keeps it for later queries. A program that can't be
    /// started is not tried again; one that has ended is started again by the next query.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    /// - `snap`: The snapshot of the present view.
    /// - `target`: The queried unit's ID.
    /// - `sites`: The target's rows from `View::impact`. Rows that get another answer are
    ///   changed in place and marked with `"type_oracle": true`.
    ///
    /// Returns:
    /// How many sites were asked about and settled, the time taken in microseconds, and the
    /// problem if there was one.
    fn settle(&self, setup: &Setup, snap: &Snapshot, target: &str, sites: &mut [V]) -> V {
        let start = Instant::now();
        let text = |row: &V, key: &str| row[key].as_str().unwrap_or_default().to_owned();
        let open: Vec<usize> = (0..sites.len())
            .filter(|i| sites[*i]["answer"] == "unknown")
            .collect();
        let questions: Vec<Question> = open
            .iter()
            .map(|i| Question {
                path: text(&sites[*i], "path"),
                start: sites[*i]["start"].as_u64().unwrap_or_default() as usize,
                expression: text(&sites[*i], "expression"),
            })
            .collect();
        let (mut asked_about, mut settled) = (0, 0);
        let mut problem = String::new();
        if !open.is_empty() {
            let key = (snap.root.clone(), setup.clone());
            let mut oracles = self.oracles.borrow_mut();
            let oracle = oracles
                .entry(key.clone())
                .or_insert_with(|| type_oracle::start(setup, &snap.root, &snap.index.files));
            match oracle {
                Err(why) => problem = why.clone(),
                Ok(oracle) => {
                    let answers = oracle.ask(&snap.root, &snap.index, &questions);
                    asked_about = answers.asked;
                    let known: Vec<(usize, String, &Meaning)> = answers
                        .meanings
                        .iter()
                        .map(|(n, meaning)| (*n, text(&sites[open[*n]], "kind"), meaning))
                        .collect();
                    let asked: Vec<(&str, &str, &Meaning)> = known
                        .iter()
                        .map(|(n, kind, meaning)| {
                            (kind.as_str(), questions[*n].expression.as_str(), *meaning)
                        })
                        .collect();
                    let decided = snap.index.settle(target, &asked);
                    for ((n, ..), decision) in known.iter().zip(decided) {
                        let Some((answer, reason)) = decision else {
                            continue;
                        };
                        let row = &mut sites[open[*n]];
                        row["answer"] = json!(answer);
                        if answer == "covered" {
                            row["declaration"] = json!(reason);
                        }
                        row["reason"] = json!(reason);
                        row["type_oracle"] = json!(true);
                        settled += 1;
                    }
                    if answers.ended {
                        oracles.remove(&key);
                    }
                    problem = answers.problem;
                }
            }
        }
        json!({"asked":asked_about,"settled":settled,"us":start.elapsed().as_micros(),"problem":problem})
    }

    /// Look up a live snapshot by view ID.
    ///
    /// Args:
    /// - `id`: Content-addressed view ID previously returned by `open` or `view`.
    ///
    /// Returns:
    /// Borrowed [`Snapshot`], or an error if `id` is unknown or has been fully released.
    fn get(&self, id: &str) -> Result<&Snapshot> {
        self.views
            .get(id)
            .ok_or_else(|| format!("unknown or released view {id}"))
    }
    /// Dispatch one worker method against the resident view table.
    ///
    /// Only `open` and `view` may read checkout or configured dependency files, and
    /// `impact` when `type_oracles` names a type checker. `impact` starts that
    /// program on first use; `open` starts one that needs long to get ready.
    /// Each successful `open` or `view` increments the handle count for the
    /// resulting view ID, and `release` decrements it (evicting the snapshot at
    /// zero). Read-only queries (`changes`, `stats`, `types`, `unit`, `outline`,
    /// `bindings`, `callees`, `lint`, `duck_types`, `impact`) leave stored views
    /// and handle counts untouched and attach `view`, `limits`, `coverage_gaps`,
    /// and `query_us` to every reply. `parse` needs no view: it reads the text it
    /// gets and replies with that text's units and `gaps`, such as a syntax error.
    ///
    /// Args:
    /// - `method`: Worker method name.
    /// - `p`: Method parameters JSON object (without the JSON-RPC envelope).
    ///
    /// Returns:
    /// JSON result payload on success, or an error string for bad parameters,
    /// unknown/released view IDs, ambiguous targets, or cross-checkout comparisons.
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
                        if !is_ts_config(path) && file.facts.ts_config {
                            continue;
                        }
                        pool.insert((dialect(path), file.hash.clone()), file.facts.clone());
                    }
                }
            }
            let (id, v) = Snapshot::read(p, base, &pool)?;
            let result = json!({"view":id,"files":v.index.files.len(),"units":v.index.defs.len(),"build_us":v.elapsed,"timings_us":v.timings,"coverage_gaps":v.index.gaps,"limits":LIMITS});
            let programs = type_oracles(p)?;
            for setup in programs.all()? {
                let files = &v.index.files;
                if setup.kind.starts_early() && files.values().any(|f| setup.kind.reads(f.language))
                {
                    self.oracles
                        .get_mut()
                        .entry((v.root.clone(), setup.clone()))
                        .or_insert_with(|| type_oracle::start(setup, &v.root, files));
                }
            }
            *self.handles.entry(id.clone()).or_default() += 1;
            // The same immutable facts may now have fresher disk stamps.
            // A synthetic overlay must not replace an equivalent disk scan.
            if p.get("files").is_none_or(V::is_null) {
                self.views.insert(id, v);
            } else {
                self.views.entry(id).or_insert(v);
            }
            return Ok(result);
        }
        if method == "parse" {
            let start = Instant::now();
            let path = string(p, "path")?;
            if matches!(
                codalu_core::Language::from_path(path),
                codalu_core::Language::Config | codalu_core::Language::Other
            ) {
                return Err(format!("{path} is in no language that has units"));
            }
            let file = parse(
                path,
                string(p, "text")?.as_bytes(),
                None,
                true,
                &Pool::new(),
            );
            return Ok(
                json!({"path":path,"content_hash":file.hash,"units":codalu_core::resolve::unit_rows(&file.facts),"gaps":file.facts.gaps,"query_us":start.elapsed().as_micros()}),
            );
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
                json!({"path":path,"content_hash":f.hash,"module":f.module,"units":v.outline_units(path),"python_exports":v.file_python_exports(path),"project":f.module.split_once("::").map(|p|p.0),"root_kind":if path.starts_with("@deps/") {"dependency"}else if f.is_test {"test"}else {"source"}})
            }
            "bindings" => {
                let name = p
                    .get("target")
                    .filter(|v| !v.is_null())
                    .map(|_| target())
                    .transpose()?;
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
                let mut confined = Map::new();
                let mut asked = vec![];
                let programs = type_oracles(p)?;
                let programs = programs.all()?;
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
                    // In both views: a function that gets out in one of them can be reached.
                    if let Some(around) = v.confined_to(&t)
                        && prev.index.confined_to(&t).is_some()
                    {
                        confined.insert(t.clone(), json!(around));
                    }
                    for (key, view) in [(id, v), (old, &prev.index)]
                        .into_iter()
                        .take(if old == id { 1 } else { 2 })
                    {
                        if !searched.insert((key, t.clone())) {
                            continue;
                        }
                        let other = if key == id { &prev.index } else { v };
                        let mut found = view.impact(&t, p["selectors"] == true, other);
                        let language = view.defs.get(&t).map(|(path, _)| view.files[path].language);
                        if key == id
                            && let Some(language) = language
                            && let Some(setup) = programs.iter().find(|s| s.kind.reads(language))
                        {
                            asked.push(self.settle(setup, snap, &t, &mut found));
                        }
                        for mut s in found {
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
                                         "review_owners":owners.len(),"confined":confined});
                // These arrays can contain thousands of nested locations. Move
                // them into the reply instead of serializing them a second time.
                report["sites"] = V::Array(sites);
                report["obligations"] = V::Array(bindings);
                if !asked.is_empty() {
                    report["type_oracle"] = V::Array(asked);
                }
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
/// Execute a `codalu` subcommand other than `parse-check`:
/// `schema`, `protocol-version`, `serve`, `stats`, `lint`, `duck_types`,
/// `impact`, or `query`.
///
/// - `schema`: prints the pretty-printed JSON Schema for
///   [`crate::protocol::Request`] to stdout and returns without initializing
///   Rayon or reading disk.
/// - `protocol-version`: prints [`crate::protocol::PROTOCOL_VERSION`] and a
///   newline to stdout and returns without initializing Rayon or reading disk.
/// - All other subcommands initialize the process-wide Rayon pool to at most 8
///   threads unless `RAYON_NUM_THREADS` is set in the environment.
/// - `serve`: reads one JSON-RPC 2.0 request per line from stdin until EOF,
///   validating each message with [`crate::protocol::validate`] and flushing a
///   single-line JSON response to stdout (`-32700` parse error, `-32600` missing
///   or wrong `jsonrpc` or `method`, `-32601` unknown method, `-32602` any other
///   validation error or a service error). Valid requests omitting `"id"` are
///   treated as notifications and produce no reply even on error.
/// - One-shot commands (`stats`, `lint`, `duck_types`, `impact`, `query`): open
///   `ROOT`, derive a second view if `JSON_PARAMS` includes `"files"` (an
///   in-memory overlay) or `"full_hash"` without `"files"` (a second disk scan),
///   run the requested method on the last view, and print pretty JSON to stdout.
///   `changes` and `impact` compare it with the first view as `old`; the other
///   methods get only the last view. Indexing may read hidden/ignored files and
///   configured dependency directories outside `ROOT`, never modifies files,
///   and never runs project code.
///
/// `serve` and `query impact` start the type checkers that `type_oracles` names in
/// the parameters.
///
/// Args:
/// - `args`: Command-line arguments following the `codalu` executable name.
///
/// Returns:
/// `Ok(())` on completion, or an error string for invalid CLI arguments,
/// thread-pool initialization errors, stdio failures, or one-shot query errors.
/// In `serve` mode, individual request errors are returned as JSON-RPC error
/// replies rather than failing `run`.
pub fn run(args: &[String]) -> Result<()> {
    if args == ["schema"] {
        println!(
            "{}",
            serde_json::to_string_pretty(&schemars::schema_for!(crate::protocol::Request)).unwrap()
        );
        return Ok(());
    }
    if args == ["protocol-version"] {
        println!("{}", crate::protocol::PROTOCOL_VERSION);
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
                                let code = if !crate::protocol::is_method(method) {
                                    -32601
                                } else {
                                    -32602
                                };
                                json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}})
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
    let (method, root, params) = match args {
        [m, r] if m == "lint" || m == "stats" || m == "duck_types" => (m.as_str(), r, json!({})),
        [m,r,t @ ..] if m=="impact" && !t.is_empty() => ("impact",r,json!({"targets":t})),
        [q,m,r] if q=="query" => (m.as_str(),r,json!({})),
        [q,m,r,p] if q=="query" => (m.as_str(),r,serde_json::from_str(p).map_err(|e|format!("{e}"))?),
        _=>return Err("expected serve, schema, protocol-version, stats ROOT, lint ROOT, duck_types ROOT, impact ROOT TARGET... or query METHOD ROOT [JSON_PARAMS]".into())
    };
    let (open_params, view_params, mut query_params) =
        crate::protocol::validate_cli_query(method, root, &params)?;
    let opened = server.request("open", &open_params)?;
    let old_view = opened["view"].clone();
    let active_view = if let Some(mut vp) = view_params {
        vp["base"] = old_view.clone();
        server.request("view", &vp)?["view"].clone()
    } else {
        old_view.clone()
    };
    if method == "changes" {
        query_params["old"] = old_view;
        query_params["new"] = active_view;
    } else {
        query_params["view"] = active_view;
        if method == "impact" && old_view != query_params["view"] {
            query_params["old"] = old_view;
        }
    }
    let answer = server.request(method, &query_params)?;
    println!("{}", serde_json::to_string_pretty(&answer).unwrap());
    Ok(())
}
