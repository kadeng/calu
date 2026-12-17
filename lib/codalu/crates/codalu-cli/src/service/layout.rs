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
    Arc, BTreeSet, Files, Map, Path, PathBuf, Pool, Result, V, dependencies, json, module,
};
use crate::protocol::Project;
use codalu_core::{Facts, SiteKind};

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

/// One configured checkout-relative import root and the namespace metadata it assigns.
struct Root {
    /// Normalized checkout-relative directory prefix.
    path: PathBuf,
    /// Owning project name (`""` in single-project mode).
    project: String,
    /// `true` when this entry came from `test_roots` rather than `source_roots`.
    test: bool,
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
    analysis: Option<Vec<PathBuf>>,
    /// Optional checkout-relative file or directory prefixes included in review output.
    judgement: Option<Vec<PathBuf>>,
    /// Checkout-relative file or directory prefixes always excluded from scans and overlays.
    exclude: Vec<PathBuf>,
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
    /// project names, unknown `depends_on` targets, and duplicate root paths.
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
                }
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
            judgement: paths("judgement")?,
            analysis: paths("analysis")?,
            exclude: paths("exclude")?.unwrap_or_default(),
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
            .is_none_or(|paths| paths.iter().any(|root| Path::new(path).starts_with(root)))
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
        !self.exclude.iter().any(|r| path.starts_with(r))
            && self
                .analysis
                .as_ref()
                .is_none_or(|a| a.iter().any(|r| overlaps(r)))
            && (self.projects.is_empty() || self.roots.iter().any(|r| overlaps(&r.path)))
    }

    /// Fast-path link reuse across body-only edits: copy `module`, `is_test`,
    /// `links`, and `star_exports` from `previous` onto edited files when
    /// nothing that affects module resolution changed.
    ///
    /// Returns `false` (leaving `files` untouched for full relinking) if any of
    /// these invalidation conditions holds:
    /// - the set of file paths changed (file added, deleted, or renamed),
    /// - this is a disk refresh (`!overlay`) and any non-empty shared or
    ///   per-project `search_roots` are configured (external dependency
    ///   directories on disk must be re-checked even if checkout files match),
    /// - any edited file changed its `imports`, `alternatives`, `specifiers`,
    ///   `exports`, `export_all`, or `raw_config` (such as `tsconfig.json`),
    /// - any edited file changed its `dependencies::import_sites` sequence,
    /// - any edited `.rs` file changed its literal `include!` paths, or
    /// - in multi-project mode, any edited file changed its qualified `text_names`.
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
        if files.len() != previous.len()
            || !overlay
                && (settings["search_roots"]
                    .as_array()
                    .is_some_and(|a| !a.is_empty())
                    || self.projects.values().any(|p| !p.search_roots.is_empty()))
        {
            return false;
        }
        let mut changed = Vec::new();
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
                || a.raw_config != b.raw_config
                || !dependencies::import_sites(file).eq(dependencies::import_sites(old))
                || path.ends_with(".rs") && !super::rust::includes(a).eq(super::rust::includes(b))
                || !self.projects.is_empty() && !text_names(a).eq(text_names(b))
            {
                return false;
            }
            changed.push(old_path);
        }
        for path in changed {
            let file = Arc::make_mut(files.get_mut(path).unwrap());
            let old = &previous[path];
            file.module.clone_from(&old.module);
            file.is_test = old.is_test;
            file.links.clone_from(&old.links);
            file.star_exports.clone_from(&old.star_exports);
        }
        true
    }

    /// Assign final module names and `is_test` flags, and load on-demand Python
    /// dependency declarations from configured `search_roots`.
    ///
    /// For Rust files, `test_roots` entries receive a `tests.` prefix (stripping
    /// any leading `crate.`), and a `main.rs` sitting alongside a `lib.rs` is
    /// named `"binary"` so its `crate::` root does not collide with `lib.rs`.
    /// Relative shared `search_roots` resolve against `checkout`; per-project
    /// `search_roots` resolve against `checkout/<project.root>` and take
    /// priority over shared roots.
    ///
    /// In multi-project mode, files are partitioned by owning project, links
    /// and star exports are cleared, Python dependencies are loaded per project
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
                file.is_test = root.test;
            } else if path.ends_with(".rs") {
                Arc::make_mut(file).module = module(path);
            }
            if path.ends_with(".rs") {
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
        let mut shared = s.clone();
        if let Some(roots) = shared["search_roots"].as_array_mut() {
            for root in roots {
                *root = json!(checkout.join(root.as_str().ok_or("expected a dependency path")?));
            }
        }
        if self.projects.is_empty() {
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
            Arc::make_mut(&mut file).links.clear();
            Arc::make_mut(&mut file).star_exports.clear();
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
    /// Always runs [`super::rust::link`] first (even in single-project mode).
    /// When `projects` is non-empty, resolves each non-Rust file's absolute
    /// imports, fallback alternatives, and [`text_names`] that are not already
    /// linked by an earlier pass (such as TypeScript `link_modules`): local
    /// project modules win over `depends_on` projects, a unique `depends_on`
    /// match binds to `<other>::<raw>`, and multiple `depends_on` matches clear
    /// the link to `""` and record an `"ambiguous project import"` gap. Relative
    /// imports (starting with `.`) are left to the resolver.
    ///
    /// Args:
    /// - `checkout`: Canonical checkout root for normalizing Rust `#[path]` and `include!` paths.
    /// - `files`: Prepared files (after `prepare` and TypeScript `link_modules`), updated in place.
    /// - `gaps`: Receives Rust link/include diagnostics and ambiguous multi-project import gaps.
    pub(super) fn link(&self, checkout: &Path, files: &mut Files, gaps: &mut Vec<V>) {
        super::rust::link(checkout, &self.projects, files, gaps);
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
            if path.ends_with(".rs") {
                continue;
            }
            let f = Arc::make_mut(f);
            let Some((name, _)) = f.module.split_once("::") else {
                continue;
            };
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
                }
            }
        }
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
