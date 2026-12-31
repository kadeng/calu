//! Map checkout paths to stable module names, project namespaces, and import links.
//!
//! In a monorepo, two projects can each contain `src/store.py`; a call in one
//! must never pick up the other's `store.save` merely because of path ordering.
//! [`Layout`] validates `analysis`, `judgement`, `exclude`, `source_roots`,
//! `test_roots`, and named `projects` once per snapshot so disk scans and
//! in-memory overlays enforce identical discovery, review, and namespace rules.
//! Only explicitly configured Python dependency directories are ever read
//! outside the checkout.

use super::{
    Arc, BTreeSet, Files, Map, Path, PathBuf, Pool, Result, V, config, dependencies, json, module,
};
use crate::protocol::Project;
use codalu_core::{Facts, SiteKind, join};
use std::borrow::Cow;
use std::collections::HashSet;

/// Yield qualified string literals from a file that may reference a module in
/// the current project or one of its declared `depends_on` projects.
///
/// Includes both structured `SiteKind::NameInText` sites and dotted
/// `SiteKind::Text` sites (such as qualified names recovered from a broken
/// config file). Never triggers external filesystem reads.
///
/// Args:
/// - `facts`: Extracted syntax facts for one source or configuration file.
///
/// Returns:
/// Iterator of unprefixed qualified names in site order.
fn text_names(facts: &Facts) -> impl Iterator<Item = &str> {
    facts
        .sites
        .iter()
        .filter(|s| {
            s.kind == SiteKind::NameInText || s.kind == SiteKind::Text && s.expr.contains('.')
        })
        .map(|s| s.expr.as_str())
}

/// Match one single path segment against a glob pattern supporting `*` (zero or
/// more characters) and `?` (one character).
///
/// Args:
/// - `pattern`: Pattern segment without `/` separators.
/// - `segment`: Path segment to test.
///
/// Returns:
/// `true` when `segment` matches `pattern`.
fn glob_segment(pattern: &str, segment: &str) -> bool {
    let p: Vec<char> = pattern.chars().collect();
    let s: Vec<char> = segment.chars().collect();
    let mut dp = vec![false; s.len() + 1];
    dp[0] = true;
    for pc in p {
        let mut next = vec![false; s.len() + 1];
        if pc == '*' {
            next[0] = dp[0];
            for j in 1..=s.len() {
                next[j] = dp[j] || next[j - 1];
            }
        } else {
            for j in 1..=s.len() {
                next[j] = dp[j - 1] && (pc == '?' || pc == s[j - 1]);
            }
        }
        dp = next;
    }
    dp[s.len()]
}

/// Match a slice of path segments against a slash-split glob pattern supporting
/// `**` (zero or more path segments), `*`, and `?`.
///
/// Args:
/// - `pattern`: Pattern segments.
/// - `segments`: Candidate relative path prefix segments.
///
/// Returns:
/// `true` when `segments` matches `pattern` completely.
fn match_path_segments(pattern: &[String], segments: &[Cow<'_, str>]) -> bool {
    let mut dp = vec![false; segments.len() + 1];
    dp[0] = true;
    for p in pattern {
        let mut next = vec![false; segments.len() + 1];
        if p == "**" {
            next[0] = dp[0];
            for j in 1..=segments.len() {
                next[j] = dp[j] || next[j - 1];
            }
        } else {
            for j in 1..=segments.len() {
                next[j] = dp[j - 1] && glob_segment(p, &segments[j - 1]);
            }
        }
        dp = next;
    }
    dp[segments.len()]
}

/// Compiled exclusion rule from `exclude`: either a literal path prefix or a
/// segment-level glob pattern supporting `*`, `**`, and `?`.
enum Exclude {
    /// Literal checkout-relative file or directory prefix.
    Prefix(PathBuf),
    /// Glob pattern split into normalized segments (single-segment globs prepend `**`).
    Glob(Vec<String>),
}

impl Exclude {
    /// Validate and compile one `exclude` entry from snapshot settings.
    ///
    /// Args:
    /// - `raw`: Raw checkout-relative path or glob string.
    ///
    /// Returns:
    /// Compiled [`Exclude`] rule, or an error if `raw` escapes the checkout.
    fn parse(raw: &str) -> Result<Self> {
        use std::path::Component;
        let rel = relative(raw)?;
        let has_glob = raw.contains(['*', '?']);
        if !has_glob {
            return Ok(Self::Prefix(rel));
        }
        let mut segments: Vec<String> = rel
            .components()
            .filter_map(|c| match c {
                Component::Normal(s) => Some(s.to_string_lossy().into_owned()),
                _ => None,
            })
            .collect();
        if segments.len() == 1 && segments[0] != "**" {
            segments.insert(0, "**".into());
        }
        Ok(Self::Glob(segments))
    }

    /// Check whether `path` or any of its ancestor directory prefixes matches this exclusion.
    ///
    /// Args:
    /// - `path`: Path relative to the checkout root.
    ///
    /// Returns:
    /// `true` when `path` is excluded.
    fn matches(&self, path: &Path) -> bool {
        use std::path::Component;
        match self {
            Self::Prefix(prefix) => path.starts_with(prefix),
            Self::Glob(pattern) => {
                let segments: Vec<Cow<'_, str>> = path
                    .components()
                    .filter_map(|c| match c {
                        Component::Normal(s) => Some(s.to_string_lossy()),
                        _ => None,
                    })
                    .collect();
                (0..=segments.len()).any(|len| match_path_segments(pattern, &segments[..len]))
            }
        }
    }
}

/// Collect top-level declaration, type, and type-alias names in a JS/TS file
/// so `restore_links` detects edits that add or remove a local binding shadowing
/// an `export *` re-export.
///
/// Args:
/// - `facts`: Extracted syntax facts for one JS/TS file.
///
/// Returns:
/// Sorted set of file-root identifier names.
fn js_top_level_names(facts: &Facts) -> BTreeSet<&str> {
    facts
        .units
        .iter()
        .filter(|u| !u.name.is_empty() && !u.name.contains('.'))
        .map(|u| u.name.as_str())
        .chain(
            facts
                .types
                .keys()
                .filter(|k| !k.contains('.'))
                .map(String::as_str),
        )
        .chain(
            facts
                .type_aliases
                .keys()
                .filter(|k| !k.contains('.'))
                .map(String::as_str),
        )
        .collect()
}

/// Collect declared unit names and imported names from one Rust file, used to
/// disambiguate `crate::*` config references when `lib.rs` and binaries coexist.
///
/// Args:
/// - `facts`: Extracted syntax facts for one `.rs` file.
///
/// Returns:
/// Sorted set of file-local unit names and import binding names.
fn rust_unit_and_import_names(facts: &Facts) -> BTreeSet<String> {
    facts
        .units
        .iter()
        .filter(|u| !u.name.is_empty())
        .map(|u| u.name.clone())
        .chain(facts.imports.keys().cloned())
        .collect()
}

/// One configured checkout-relative import root and the namespace metadata it assigns.
struct Root {
    /// Normalized checkout-relative directory prefix.
    path: PathBuf,
    /// Owning project name (`""` in single-project mode).
    project: String,
    /// `true` when this entry came from `test_roots` rather than `source_roots`.
    test: bool,
}

/// A scope given as checkout-relative files and directories (`analysis`, `judgement`).
///
/// A caller may name every file of a checkout one by one, so a lookup must not
/// compare a path with each entry: a disk scan asks once per directory entry.
/// Both questions here cost the depth of the asked path, whatever the number of
/// entries.
struct Prefixes {
    /// The entries as given, normalized by [`relative`].
    entries: HashSet<PathBuf>,
    /// Every proper ancestor directory of an entry, the checkout root (`""`) included.
    above: HashSet<PathBuf>,
}

impl Prefixes {
    /// Index a list of scope entries.
    ///
    /// Args:
    /// - `paths`: Normalized checkout-relative files or directories.
    ///
    /// Returns:
    /// The set of entries and of their ancestor directories.
    fn new(paths: Vec<PathBuf>) -> Self {
        let above = paths
            .iter()
            .flat_map(|p| p.ancestors().skip(1).map(Path::to_path_buf))
            .collect();
        Self {
            entries: paths.into_iter().collect(),
            above,
        }
    }

    /// Check whether an entry names `path` or a directory above it.
    ///
    /// Args:
    /// - `path`: Checkout-relative path.
    ///
    /// Returns:
    /// `true` when `path` equals an entry or lies below one, compared component by component.
    fn covers(&self, path: &Path) -> bool {
        path.ancestors().any(|p| self.entries.contains(p))
    }

    /// Check whether a directory has to be entered to reach an entry below it.
    ///
    /// Args:
    /// - `dir`: Checkout-relative directory.
    ///
    /// Returns:
    /// `true` when `dir` is a proper ancestor of an entry.
    fn leads_to(&self, dir: &Path) -> bool {
        self.above.contains(dir)
    }
}

/// Validated path-filtering, project-ownership, and import-linking rules for a checkout.
///
/// In single-project mode, standalone `source_roots` and `test_roots` adjust
/// module names and test classification without restricting file discovery.
/// When `projects` is configured, discovery is additionally restricted to the
/// union of all projects' roots. `judgement` narrows reported callers and lint
/// diagnostics independently of `analysis` discovery.
pub(super) struct Layout {
    /// Optional checkout-relative file or directory prefixes included in indexing.
    analysis: Option<Prefixes>,
    /// Optional checkout-relative file or directory prefixes included in review output.
    judgement: Option<Prefixes>,
    /// Checkout-relative path prefixes or globs always excluded from scans and overlays.
    exclude: Vec<Exclude>,
    /// All configured source and test roots, sorted longest-path-first so the most specific root wins.
    roots: Vec<Root>,
    /// Named project definitions keyed by `Project::name` (empty in single-project mode).
    projects: Map<String, Project>,
}

/// Validate and normalize a checkout-relative path without touching disk.
///
/// Rejects absolute paths, Windows prefixes, and parent (`..`) components, and
/// strips `.` segments so both `""` and `"."` normalize to the checkout root.
/// Symlink rejection happens during directory traversal, not here.
///
/// Args:
/// - `raw`: Path string from `analysis`, `judgement`, `exclude`, or project root settings.
///
/// Returns:
/// Normalized relative `PathBuf`, or an error if `raw` escapes or is absolute.
fn relative(raw: &str) -> Result<PathBuf> {
    use std::path::Component;
    if Path::new(raw)
        .components()
        .any(|c| !matches!(c, Component::Normal(_) | Component::CurDir))
    {
        return Err(format!("expected checkout-relative path: {raw}"));
    }
    Ok(Path::new(raw)
        .components()
        .filter(|c| *c != Component::CurDir)
        .collect())
}

impl Layout {
    /// Parse and validate discovery, judgement, root, and multi-project settings.
    ///
    /// Sorts roots by descending path component count so ownership is
    /// deterministic and independent of traversal order (the longest matching
    /// root always wins). Rejects empty `projects` lists, mixing top-level
    /// `source_roots`/`test_roots` with `projects`, invalid or duplicate
    /// project names, unknown, self, or cyclic `depends_on` targets, and
    /// duplicate root paths.
    ///
    /// Args:
    /// - `s`: Normalized snapshot settings JSON object.
    ///
    /// Returns:
    /// Validated [`Layout`], or an error describing the first invalid setting.
    pub(super) fn parse(s: &V) -> Result<Self> {
        let paths = |key: &str| -> Result<Option<Vec<PathBuf>>> {
            if s[key].is_null() {
                return Ok(None);
            }
            s[key]
                .as_array()
                .ok_or("expected path list")?
                .iter()
                .map(|v| relative(v.as_str().ok_or("expected path")?))
                .collect::<Result<Vec<_>>>()
                .map(Some)
        };
        let excludes = if s["exclude"].is_null() {
            vec![]
        } else {
            s["exclude"]
                .as_array()
                .ok_or("expected path list")?
                .iter()
                .map(|v| Exclude::parse(v.as_str().ok_or("expected path")?))
                .collect::<Result<Vec<_>>>()?
        };
        let mut roots = vec![];
        let mut projects = Map::new();
        let mut add = |name: &str, base: &Path, source: Vec<PathBuf>, tests: Vec<PathBuf>| {
            for (paths, test) in [(source, false), (tests, true)] {
                for sub in paths {
                    roots.push(Root {
                        path: base.join(sub),
                        project: name.into(),
                        test,
                    });
                }
            }
        };
        if !s["projects"].is_null() {
            let items: Vec<Project> =
                serde_json::from_value(s["projects"].clone()).map_err(|e| e.to_string())?;
            if items.is_empty() || !s["source_roots"].is_null() || !s["test_roots"].is_null() {
                return Err("specify source_roots and test_roots inside each project".into());
            }
            for project in items {
                let name = &project.name;
                if name.is_empty()
                    || !name
                        .chars()
                        .all(|c| c.is_alphanumeric() || matches!(c, '_' | '-'))
                    || projects.contains_key(name)
                {
                    return Err(format!("invalid or repeated project name {name}"));
                }
                let source = project
                    .source_roots
                    .as_ref()
                    .map(|v| v.iter().map(|p| relative(p)).collect::<Result<Vec<_>>>())
                    .transpose()?
                    .unwrap_or_else(|| vec![PathBuf::new()]);
                let tests = project
                    .test_roots
                    .iter()
                    .map(|p| relative(p))
                    .collect::<Result<Vec<_>>>()?;
                add(name, &relative(&project.root)?, source, tests);
                projects.insert(name.clone(), project);
            }
            for p in projects.values() {
                for dep in &p.depends_on {
                    if !projects.contains_key(dep) {
                        return Err(format!("unknown project dependency {dep}"));
                    }
                    if dep == &p.name {
                        return Err(format!("cyclic project dependency involving {dep}"));
                    }
                }
            }
            let mut state: Map<&str, u8> = Map::new();
            /// Visit `name` during DFS over `depends_on` edges to detect dependency cycles.
            ///
            /// Args:
            /// - `name`: Current project node being explored.
            /// - `projects`: Project definitions map.
            /// - `state`: Three-color visitation map (`1` = active stack, `2` = finished).
            ///
            /// Returns:
            /// `Ok(())` when reachable subgraph is acyclic, or `Err` naming the cyclic dependency.
            fn check_cycle<'a>(
                name: &'a str,
                projects: &'a Map<String, Project>,
                state: &mut Map<&'a str, u8>,
            ) -> Result<()> {
                match state.get(name).copied().unwrap_or(0) {
                    2 => return Ok(()),
                    1 => return Err(format!("cyclic project dependency involving {name}")),
                    _ => {}
                }
                state.insert(name, 1);
                for dep in &projects[name].depends_on {
                    check_cycle(dep, projects, state)?;
                }
                state.insert(name, 2);
                Ok(())
            }
            for name in projects.keys() {
                check_cycle(name, &projects, &mut state)?;
            }
        } else {
            add(
                "",
                Path::new(""),
                paths("source_roots")?.unwrap_or_default(),
                paths("test_roots")?.unwrap_or_default(),
            );
        }
        roots.sort_by_key(|r| std::cmp::Reverse(r.path.components().count()));
        let mut seen = BTreeSet::new();
        for root in &roots {
            if !seen.insert(&root.path) {
                return Err(format!("ambiguous project root {}", root.path.display()));
            }
        }
        Ok(Self {
            judgement: paths("judgement")?.map(Prefixes::new),
            analysis: paths("analysis")?.map(Prefixes::new),
            exclude: excludes,
            roots,
            projects,
        })
    }

    /// Check whether a checkout file falls within the configured `judgement` scope.
    ///
    /// Omitting `judgement` includes every indexed checkout file; an empty
    /// `judgement` list excludes all files.
    ///
    /// Args:
    /// - `path`: Checkout-relative file path.
    ///
    /// Returns:
    /// `true` if `path` should contribute review sites, lint diagnostics, and duck types.
    pub(super) fn reviews(&self, path: &str) -> bool {
        self.judgement
            .as_ref()
            .is_none_or(|scope| scope.covers(Path::new(path)))
    }

    /// Decide whether a file or directory is included in indexing, applying the
    /// same rules to disk scans and in-memory overlays.
    ///
    /// Exclusions always win. When `dir` is `true`, ancestor directories of
    /// included `analysis` or project roots also return `true` so directory
    /// traversal can reach the roots below them.
    ///
    /// Args:
    /// - `path`: Path relative to the checkout root.
    /// - `dir`: `true` when checking whether to descend into a directory.
    ///
    /// Returns:
    /// `true` if the file should be indexed or the directory should be traversed.
    pub(super) fn includes(&self, path: &Path, dir: bool) -> bool {
        let overlaps = |r: &Path| path.starts_with(r) || dir && r.starts_with(path);
        !self.exclude.iter().any(|e| e.matches(path))
            && self
                .analysis
                .as_ref()
                .is_none_or(|a| a.covers(path) || dir && a.leads_to(path))
            && (self.projects.is_empty() || self.roots.iter().any(|r| overlaps(&r.path)))
    }

    /// Fast-path link reuse across body-only edits: copy `module`, `source_root`,
    /// `is_test`, `links`, `module_exports`, `default_export`, `parent_modules`,
    /// `namespaces` and `scoped_links` from `previous` onto edited files when nothing that
    /// affects module resolution changed.
    ///
    /// Returns `false` (leaving `files` untouched for full relinking) if any of
    /// these invalidation conditions holds:
    /// - the set of file paths changed (file added, deleted, or renamed),
    /// - this is a disk refresh (`!overlay`) and any non-empty shared or
    ///   per-project `search_roots` are configured (external dependency
    ///   directories on disk must be re-checked even if checkout files match),
    /// - any edited file changed its `imports`, `alternatives`, `specifiers`,
    ///   `exports`, `export_all`, `reexports`, `cjs_export`, `submodules`,
    ///   `value_aliases`, the package of a Kotlin, Java or C# file,
    ///   `raw_config` (such as `tsconfig.json`), or `ts_config`
    ///   (or, when JS/TS re-exports exist, a JS/TS file's top-level names),
    /// - any edited file changed its `dependencies::import_sites` sequence or
    ///   (when `search_roots` are configured) its `dependencies::seed_project_refs`
    ///   target requests,
    /// - any edited `.rs` file changed its literal `include!` paths, inline
    ///   `mod` declarations, or (when configs reference `crate::*` across
    ///   multiple crates) unit/import names,
    /// - with several projects, or without a package, any edited Kotlin, Java or C# file changed
    ///   its top-level names, or
    /// - any edited file in multi-project mode, or any edited configuration
    ///   file when the previous snapshot has a Rust crate root other than `crate`
    ///   (`binary`, `bin.<name>`, or a test), changed its qualified `text_names`.
    ///
    /// Args:
    /// - `files`: Newly parsed files for the snapshot, updated in place on success.
    /// - `previous`: Linked files from the base snapshot under the same settings.
    /// - `overlay`: `true` for an in-memory overlay (reusing base `@deps/` files); `false` for a disk refresh.
    /// - `settings`: Snapshot settings JSON object (inspected for `search_roots`).
    ///
    /// Returns:
    /// `true` after restoring links onto all changed files, or `false` without
    /// modifying `files` when full preparation and linking are required.
    pub(super) fn restore_links(
        &self,
        files: &mut Files,
        previous: &Files,
        overlay: bool,
        settings: &V,
    ) -> bool {
        let has_search_roots = settings["search_roots"]
            .as_array()
            .is_some_and(|a| !a.is_empty())
            || self.projects.values().any(|p| !p.search_roots.is_empty());
        if files.len() != previous.len() || !overlay && has_search_roots {
            return false;
        }
        let mut changed = Vec::new();
        let has_multiple_rust_crates = previous.values().any(|f| {
            if !f.language.is_rust() {
                return false;
            }
            if f.is_test {
                return true;
            }
            let unprefixed = f.module.split_once("::").map_or(f.module.as_str(), |p| p.1);
            unprefixed == "binary"
                || unprefixed.starts_with("binary.")
                || unprefixed.starts_with("bin.")
        });
        let has_config_crate_refs = has_multiple_rust_crates
            && previous.iter().any(|(p, f)| {
                config::supported(p) && text_names(&f.facts).any(|n| n.starts_with("crate."))
            });
        let has_ts_reexports = previous.values().any(|f| {
            f.language.is_js_ts()
                && (!f.facts.export_all.is_empty() || !f.facts.reexports.is_empty())
        });
        let project_modules = |old: &codalu_core::resolve::File| -> BTreeSet<String> {
            if self.projects.is_empty() {
                previous
                    .iter()
                    .filter(|(p, _)| !p.starts_with("@deps/"))
                    .map(|(_, f)| f.module.clone())
                    .collect()
            } else {
                let proj = old.module.split_once("::").map_or("", |p| p.0);
                previous
                    .iter()
                    .filter(|(p, _)| !p.starts_with("@deps/"))
                    .filter_map(|(_, f)| {
                        f.module
                            .split_once("::")
                            .filter(|(n, _)| *n == proj)
                            .map(|(_, m)| m.to_owned())
                    })
                    .collect()
            }
        };
        for ((path, file), (old_path, old)) in files.iter().zip(previous) {
            if path != old_path {
                return false;
            }
            if Arc::ptr_eq(file, old) {
                continue;
            }
            let (a, b) = (&file.facts, &old.facts);
            if a.imports != b.imports
                || a.alternatives != b.alternatives
                || a.specifiers != b.specifiers
                || a.exports != b.exports
                || a.export_all != b.export_all
                || a.reexports != b.reexports
                || a.cjs_export != b.cjs_export
                || a.submodules != b.submodules
                || a.value_aliases != b.value_aliases
                || !same_package(a, b)
                || (!self.projects.is_empty()
                    || a.scoping.as_ref().is_some_and(|s| s.package.is_empty()))
                    && file.language.has_packages()
                    && !super::packages::declared_names(file)
                        .eq(super::packages::declared_names(old))
                || a.raw_config != b.raw_config
                || a.ts_config != b.ts_config
                || has_ts_reexports
                    && file.language.is_js_ts()
                    && js_top_level_names(a) != js_top_level_names(b)
                || !dependencies::import_sites(file).eq(dependencies::import_sites(old))
                || has_search_roots
                    && file.language.is_python()
                    && !dependencies::seed_refs_match(path, old, file, &project_modules(old))
                || file.language.is_rust()
                    && (!super::rust::includes(a).eq(super::rust::includes(b))
                        || super::rust::inline_modules(a) != super::rust::inline_modules(b)
                        || has_config_crate_refs
                            && rust_unit_and_import_names(a) != rust_unit_and_import_names(b))
                || (!self.projects.is_empty()
                    || has_multiple_rust_crates && config::supported(path))
                    && !text_names(a).eq(text_names(b))
            {
                return false;
            }
            changed.push(old_path);
        }
        for path in changed {
            let file = Arc::make_mut(files.get_mut(path).unwrap());
            let old = &previous[path];
            file.module.clone_from(&old.module);
            file.source_root.clone_from(&old.source_root);
            file.is_test = old.is_test;
            file.links.clone_from(&old.links);
            file.module_exports.clone_from(&old.module_exports);
            file.default_export.clone_from(&old.default_export);
            file.parent_modules.clone_from(&old.parent_modules);
            file.scoped_links.clone_from(&old.scoped_links);
            file.namespaces.clone_from(&old.namespaces);
        }
        true
    }

    /// Assign final module names and `is_test` flags, and load on-demand Python
    /// dependency declarations from configured `search_roots`.
    ///
    /// For Rust files, `test_roots` entries receive a `tests.` prefix (stripping
    /// any leading `crate.`), a crate's root `main.rs` sitting alongside `lib.rs`
    /// (along with child modules declared solely by `main.rs`, such as `mod cli;`)
    /// uses `"binary"`, and `bin/*.rs` / `bin/*/main.rs` binaries isolate under
    /// `bin.<name>` unless `bin.rs` / `bin/mod.rs` exists in that crate.
    /// Relative shared `search_roots` resolve against `checkout`; per-project
    /// `search_roots` resolve against `checkout/<project.root>` and take
    /// priority over shared roots.
    ///
    /// Without projects, the links of configuration files are cleared so that
    /// [`Layout::link`] sets them anew.
    /// In multi-project mode, files are partitioned by owning project, per-view
    /// link and export tables are cleared, Python dependencies are loaded per project
    /// (suppressing `"missing dependency declaration"` gaps that another
    /// `depends_on` project supplies), and every module and `@deps/` key is
    /// prefixed with `<project>::` / `@deps/<project>/`. May read Python files
    /// outside `checkout` under configured `search_roots`; never runs code.
    ///
    /// Args:
    /// - `checkout`: Canonical checkout root directory.
    /// - `s`: Snapshot settings JSON object containing optional shared `search_roots`.
    /// - `files`: Indexed checkout files (plus cached `@deps/` entries on overlays), updated in place.
    /// - `gaps`: Receives missing-dependency, I/O, and budget-exhaustion diagnostics.
    /// - `pool`: Cross-view syntax cache for newly read dependency files.
    ///
    /// Returns:
    /// `Ok(())` on success, or an error for an unresolvable `search_roots` entry
    /// or a file outside configured project roots (callers should discard `files` on error).
    pub(super) fn prepare(
        &self,
        checkout: &Path,
        s: &V,
        files: &mut Files,
        gaps: &mut Vec<V>,
        pool: &Pool,
    ) -> Result<()> {
        // Track `main.rs` files that share a directory with `lib.rs` so the
        // binary gets module `"binary"` instead of colliding with `lib.rs`'s `"crate"`.
        let binaries: BTreeSet<_> = files
            .keys()
            .filter(|path| {
                let Some(dir) = path.strip_suffix("main.rs") else {
                    return false;
                };
                (dir.is_empty() || dir.ends_with('/'))
                    && files.contains_key(&format!("{dir}lib.rs"))
            })
            .cloned()
            .collect();
        let mut rust_rel: Map<String, String> = Map::new();
        let mut rust_group: Map<String, (String, PathBuf)> = Map::new();
        for (path, file) in files.iter_mut() {
            if path.starts_with("@deps/") {
                continue;
            }
            if let Some(root) = self
                .roots
                .iter()
                .find(|r| Path::new(path).starts_with(&r.path))
            {
                let rel = Path::new(path)
                    .strip_prefix(&root.path)
                    .unwrap()
                    .to_str()
                    .unwrap();
                let file = Arc::make_mut(file);
                file.module = module(rel);
                file.source_root = root.path.to_string_lossy().into_owned();
                file.is_test = root.test;
                if file.language.is_rust() {
                    rust_rel.insert(path.clone(), rel.to_owned());
                    rust_group.insert(path.clone(), (root.project.clone(), root.path.clone()));
                }
            } else {
                let file = Arc::make_mut(file);
                file.source_root.clear();
                if file.language.is_rust() {
                    file.module = module(path);
                    rust_rel.insert(path.clone(), path.clone());
                    rust_group.insert(path.clone(), (String::new(), PathBuf::new()));
                }
            }
            if file.language.is_rust() {
                let file = Arc::make_mut(file);
                if file.is_test {
                    file.module = format!(
                        "tests.{}",
                        file.module.strip_prefix("crate.").unwrap_or(&file.module)
                    );
                } else if file.module == "crate" && binaries.contains(path) {
                    file.module = "binary".into();
                }
            }
        }
        // Isolate `src/bin/*.rs` and `src/bin/<name>/main.rs` binary crates when no
        // `bin.rs` / `bin/mod.rs` library module exists in the same crate root.
        let groups_with_bin_mod: BTreeSet<_> = files
            .iter()
            .filter(|(_, f)| f.language.is_rust() && !f.is_test && f.module == "crate.bin")
            .filter_map(|(p, _)| rust_group.get(p).cloned())
            .collect();
        for (path, file) in files.iter_mut() {
            if !file.language.is_rust() || file.is_test {
                continue;
            }
            let Some(group) = rust_group.get(path) else {
                continue;
            };
            if groups_with_bin_mod.contains(group) {
                continue;
            }
            let Some(rel) = rust_rel.get(path) else {
                continue;
            };
            let trimmed = rel.strip_prefix("src/").unwrap_or(rel);
            if let Some(after_bin) = trimmed.strip_prefix("bin/")
                && let Some(stripped) = file.module.strip_prefix("crate.")
            {
                // Only `bin/<name>/main.rs` (one directory below `bin/`) is a binary crate root;
                // nested `bin/<name>/sub/main.rs` remains a regular submodule `bin.<name>.sub.main`.
                let is_bin_dir_main =
                    after_bin.ends_with("/main.rs") && after_bin.matches('/').count() == 1;
                let next = if is_bin_dir_main {
                    stripped.strip_suffix(".main").unwrap_or(stripped)
                } else {
                    stripped
                }
                .to_owned();
                Arc::make_mut(file).module = next;
            }
        }
        // Reassign `main.rs`-only child modules (`mod cli;` declared in `src/main.rs`
        // and not in the sibling `src/lib.rs`) from `crate.<m>` to `binary.<m>`. A nested
        // `main.rs` is an ordinary module of the crate, so its children are not at `crate.<m>`.
        for main_path in &binaries {
            if files[main_path].module != "binary" {
                continue;
            }
            let Some(group) = rust_group.get(main_path).cloned() else {
                continue;
            };
            let dir = main_path.strip_suffix("main.rs").unwrap();
            let lib_path = format!("{dir}lib.rs");
            let lib_subs = files.get(&lib_path).map(|f| &f.facts.submodules);
            let to_reassign: Vec<String> = files[main_path]
                .facts
                .submodules
                .iter()
                .filter(|m| {
                    !m.contains('.') && !lib_subs.is_some_and(|subs| subs.contains(m.as_str()))
                })
                .cloned()
                .collect();
            if !to_reassign.is_empty() {
                for (p, file) in files.iter_mut() {
                    if rust_group.get(p) != Some(&group) || file.is_test {
                        continue;
                    }
                    for m in &to_reassign {
                        let prefix = format!("crate.{m}");
                        if file.module == prefix || file.module.starts_with(&format!("{prefix}.")) {
                            let rest = file.module.strip_prefix("crate.").unwrap().to_owned();
                            Arc::make_mut(file).module = format!("binary.{rest}");
                            break;
                        }
                    }
                }
            }
        }
        let mut shared = s.clone();
        if let Some(roots) = shared["search_roots"].as_array_mut() {
            for root in roots {
                *root = json!(checkout.join(root.as_str().ok_or("expected a dependency path")?));
            }
        }
        if self.projects.is_empty() {
            // `link` keeps the links a configuration file has, so those of the previous
            // view have to go: the symbol they name may have moved to another crate.
            for (path, file) in files.iter_mut() {
                if config::supported(path) && !file.links.is_empty() {
                    Arc::make_mut(file).links.clear();
                }
            }
            super::packages::name_modules(files);
            return dependencies::python(files, &shared, gaps, pool);
        }
        let mut groups: Map<String, Files> = Map::new();
        for (path, mut file) in std::mem::take(files) {
            let (name, path) = if let Some(dep) = path.strip_prefix("@deps/") {
                let Some((name, rel)) = dep.split_once('/') else {
                    continue;
                };
                Arc::make_mut(&mut file).module = module(rel);
                (name.to_owned(), format!("@deps/{rel}"))
            } else {
                let root = self
                    .roots
                    .iter()
                    .find(|r| Path::new(&path).starts_with(&r.path))
                    .ok_or("file outside project roots")?;
                (root.project.clone(), path)
            };
            let file_mut = Arc::make_mut(&mut file);
            file_mut.links.clear();
            file_mut.module_exports.clear();
            file_mut.default_export = None;
            file_mut.parent_modules.clear();
            file_mut.scoped_links.clear();
            groups.entry(name).or_default().insert(path, file);
        }
        let available: Map<_, _> = groups
            .iter()
            .map(|(name, group)| {
                (
                    name.clone(),
                    group
                        .values()
                        .map(|f| f.module.clone())
                        .collect::<BTreeSet<_>>(),
                )
            })
            .collect();
        for (name, mut group) in groups {
            let project = &self.projects[&name];
            let mut options = shared.clone();
            if !project.search_roots.is_empty() {
                let mut roots: Vec<_> = project
                    .search_roots
                    .iter()
                    .map(|r| json!(checkout.join(&project.root).join(r)))
                    .collect();
                roots.extend(
                    shared["search_roots"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .cloned(),
                );
                options["search_roots"] = V::Array(roots);
            }
            let mut missing = vec![];
            super::packages::name_modules(&mut group);
            dependencies::python(&mut group, &options, &mut missing, pool)?;
            gaps.extend(missing.into_iter().filter(|gap| {
                let Some(import) = gap["name"].as_str() else {
                    return true;
                };
                !project.depends_on.iter().any(|p| {
                    available
                        .get(p)
                        .is_some_and(|modules| contains_module(modules, import))
                })
            }));
            for (path, mut file) in group {
                Arc::make_mut(&mut file).module = format!("{name}::{}", file.module);
                let key = if let Some(dep) = path.strip_prefix("@deps/") {
                    format!("@deps/{name}/{dep}")
                } else {
                    path
                };
                files.insert(key, file);
            }
        }
        Ok(())
    }

    /// Link Rust crates/modules and, in multi-project mode, bind non-Rust
    /// absolute imports and qualified text literals to their owning project.
    ///
    /// Always runs [`super::rust::link`] and [`super::packages::link`] first (even in
    /// single-project mode), and then disambiguates `crate::*` references in configuration files when a
    /// project contains more than one Rust crate root (`lib.rs`, `main.rs`,
    /// `bin/*`, or an integration test). A symbol that exactly one crate defines
    /// or imports binds to that crate. Several matches clear the link to `""` and
    /// record an `"ambiguous Rust crate reference"` gap. Without a match, this
    /// pass adds neither a link nor a gap.
    ///
    /// When `projects` is non-empty, resolves for each file, except those in Rust, Kotlin,
    /// Java and C# (linked above) and in C, C++ and CUDA (not linked here), the absolute
    /// imports, fallback alternatives, and [`text_names`] that are not already
    /// linked by an earlier pass (such as TypeScript `link_modules`): local
    /// project modules win over `depends_on` projects, a unique `depends_on`
    /// match binds to `<other>::<raw>`, Rust cross-project crate prefixes in
    /// configuration files (`my_lib::A::get` / `my-lib::A::get`) bind to
    /// `<other>::crate.<rest>`, and multiple matches clear the link to `""` and
    /// record an `"ambiguous project import"` gap. Relative imports (starting
    /// with `.`) are left to the resolver.
    ///
    /// Args:
    /// - `checkout`: Canonical checkout root for normalizing Rust `#[path]` and `include!` paths.
    /// - `files`: Prepared files (after `prepare` and TypeScript `link_modules`), updated in place.
    /// - `gaps`: Receives Rust link/include diagnostics, ambiguous Rust crate references in
    ///   configuration files, and ambiguous multi-project import gaps.
    pub(super) fn link(&self, checkout: &Path, files: &mut Files, gaps: &mut Vec<V>) {
        super::rust::link(checkout, &self.projects, files, gaps);
        super::packages::link(&self.projects, files);
        // Index Rust crate roots and defined/imported symbols per (project, crate_root)
        // so config references like `crate::entry` can bind cleanly when `lib.rs` and
        // `main.rs` / `bin/*` coexist in the same project.
        let mut rust_crates: Map<String, BTreeSet<String>> = Map::new();
        let mut rust_symbols: Map<(String, String), BTreeSet<String>> = Map::new();
        for f in files.values() {
            if !f.language.is_rust() {
                continue;
            }
            let (proj, unprefixed) = f.module.split_once("::").unwrap_or(("", &f.module));
            let root_full = super::rust::crate_root(&f.module, f.is_test);
            let root_unprefixed = root_full.split_once("::").map_or(root_full, |p| p.1);
            rust_crates
                .entry(proj.to_owned())
                .or_default()
                .insert(root_unprefixed.to_owned());
            let rel_mod = unprefixed
                .strip_prefix(root_unprefixed)
                .and_then(|r| r.strip_prefix('.'))
                .unwrap_or("");
            let syms = rust_symbols
                .entry((proj.to_owned(), root_unprefixed.to_owned()))
                .or_default();
            for sym in rust_unit_and_import_names(&f.facts) {
                syms.insert(join(rel_mod, &sym));
            }
        }
        for (path, f) in files.iter_mut() {
            if !config::supported(path) {
                continue;
            }
            let proj = f.module.split_once("::").map_or("", |p| p.0).to_owned();
            let Some(crates) = rust_crates.get(&proj) else {
                continue;
            };
            if crates.len() <= 1 {
                continue;
            }
            let f = Arc::make_mut(f);
            let crate_refs: Vec<String> = text_names(&f.facts)
                .filter(|n| n.starts_with("crate."))
                .map(str::to_owned)
                .collect();
            for raw in crate_refs {
                if f.links.contains_key(&raw) {
                    continue;
                }
                let rest = raw.strip_prefix("crate.").unwrap();
                let matches: Vec<&String> = crates
                    .iter()
                    .filter(|cr| {
                        rust_symbols
                            .get(&(proj.clone(), (*cr).clone()))
                            .is_some_and(|syms| syms.contains(rest))
                    })
                    .collect();
                if let [only] = matches.as_slice() {
                    let target = if proj.is_empty() {
                        format!("{only}.{rest}")
                    } else {
                        format!("{proj}::{only}.{rest}")
                    };
                    f.links.insert(raw, target);
                } else if matches.len() > 1 {
                    f.links.insert(raw.clone(), String::new());
                    gaps.push(
                        json!({"path":path,"name":raw,"cause":"ambiguous Rust crate reference"}),
                    );
                }
            }
        }
        if self.projects.is_empty() {
            return;
        }
        let mut modules: Map<String, BTreeSet<String>> = Map::new();
        for file in files.values() {
            if let Some((name, m)) = file.module.split_once("::") {
                let names = modules.entry(name.to_owned()).or_default();
                names.insert(m.into());
                // Also register the top-level package segment so namespace packages
                // without an `__init__.py` still match `import pkg` or `pkg.sub`.
                if let Some((base, _)) = m.split_once('.') {
                    names.insert(base.into());
                }
            }
        }
        for (path, f) in files.iter_mut() {
            if f.language.is_nominal() {
                continue;
            }
            let f = Arc::make_mut(f);
            let Some((name, _)) = f.module.split_once("::") else {
                continue;
            };
            let is_config = config::supported(path);
            let deps = &self.projects[name].depends_on;
            let imports = f
                .facts
                .imports
                .values()
                .chain(f.facts.alternatives.values().flatten())
                .map(String::as_str)
                .chain(text_names(&f.facts));
            for raw in imports {
                if raw.starts_with('.') || f.links.contains_key(raw) || raw.is_empty() {
                    continue;
                }
                let local = modules.get(name).is_some_and(|ms| contains_module(ms, raw));
                let candidates = deps
                    .iter()
                    .filter(|p| modules.get(*p).is_some_and(|ms| contains_module(ms, raw)))
                    .collect::<Vec<_>>();
                if local {
                    f.links.insert(raw.to_owned(), format!("{name}::{raw}"));
                } else if let [other] = candidates.as_slice() {
                    f.links.insert(raw.to_owned(), format!("{other}::{raw}"));
                } else if candidates.len() > 1 {
                    f.links.insert(raw.to_owned(), String::new());
                    gaps.push(json!({"path":path,"name":raw,"cause":"ambiguous project import","projects":candidates}));
                } else if is_config && let Some((prefix, rest)) = raw.split_once('.') {
                    let norm = prefix.replace('-', "_");
                    let rust_matches: Vec<&str> = std::iter::once(name)
                        .chain(deps.iter().map(String::as_str))
                        .filter(|p| {
                            p.replace('-', "_") == norm
                                && modules.get(*p).is_some_and(|ms| ms.contains("crate"))
                        })
                        .collect();
                    if let [only] = rust_matches.as_slice() {
                        f.links
                            .insert(raw.to_owned(), format!("{only}::crate.{rest}"));
                    } else if rust_matches.len() > 1 {
                        f.links.insert(raw.to_owned(), String::new());
                        gaps.push(json!({"path":path,"name":raw,"cause":"ambiguous project import","projects":rust_matches}));
                    }
                }
            }
        }
    }
}

/// Compare the packages that two versions of a file name in their headers.
///
/// Args:
/// - `a`: One version's facts.
/// - `b`: The other version's facts.
///
/// Returns:
/// `true` if both name the same packages or have none, and give other files the same imports.
fn same_package(a: &Facts, b: &Facts) -> bool {
    match (&a.scoping, &b.scoping) {
        (Some(a), Some(b)) => {
            a.package == b.package
                && a.inner_packages == b.inner_packages
                && a.shared_imports == b.shared_imports
        }
        (a, b) => a.is_none() && b.is_none(),
    }
}

/// Check whether a project's module set supplies an absolute import or one of its parent modules.
///
/// Args:
/// - `modules`: Unprefixed module names present in one project.
/// - `name`: Absolute dotted import target, which may end in a symbol name rather than a module.
///
/// Returns:
/// `true` if `name` itself or any dotted prefix of `name` is in `modules`.
fn contains_module(modules: &BTreeSet<String>, mut name: &str) -> bool {
    loop {
        if modules.contains(name) {
            return true;
        }
        let Some((head, _)) = name.rsplit_once('.') else {
            return false;
        };
        name = head;
    }
}
