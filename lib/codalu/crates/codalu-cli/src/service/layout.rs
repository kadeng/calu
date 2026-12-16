//! Give source files stable names when a checkout contains several projects.
//!
//! Two projects can both contain `src/store.py`. A call in one mustn't pick
//! up the other's `store.save` just because its path sorts first. Each named
//! project owns a set of roots and declares which other projects may supply
//! imports. Only explicitly configured dependency directories are read outside
//! the checkout. Both disk scans and overlays use these rules.

use super::{
    Arc, BTreeSet, Files, Map, Path, PathBuf, Pool, Result, V, dependencies, json, module,
};
use crate::protocol::Project;
use codalu_core::{Facts, SiteKind};

/// Select qualified literals that may name a local module or one supplied
/// by a project dependency. A string never triggers an external file read.
///
/// Args:
/// - `facts`: Syntax for one source or configuration file.
///
/// Returns:
/// Qualified names in site order, without project prefixes.
fn text_names(facts: &Facts) -> impl Iterator<Item = &str> {
    facts
        .sites
        .iter()
        .filter(|s| s.kind == SiteKind::NameInText)
        .map(|s| s.expr.as_str())
}

/// One checkout-relative import root and the project and source kind it assigns to files.
struct Root {
    path: PathBuf,
    project: String,
    test: bool,
}
/// Validated path and import rules for one checkout. A standalone source
/// root changes module names. Named projects also limit discovery to the
/// union of their roots. Judgement narrows reported callers independently.
pub(super) struct Layout {
    analysis: Option<Vec<PathBuf>>,
    judgement: Option<Vec<PathBuf>>,
    exclude: Vec<PathBuf>,
    roots: Vec<Root>,
    projects: Map<String, Project>,
}

/// Normalize a path without reading the filesystem. A single dot selects
/// the checkout root. Discovery is responsible for symlinks.
///
/// Args:
/// - `raw`: Path from an analysis, judgement, exclusion or project option.
///
/// Returns:
/// Relative path, or an error for a parent component, prefix or absolute path.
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
    /// Make ownership independent of directory traversal order. The longest
    /// matching root wins. Validate named dependencies before indexing any files.
    ///
    /// Args:
    /// - `s`: Worker settings for the checkout, including optional named projects.
    ///
    /// Returns:
    /// The layout, or an error for inconsistent roots, scopes or dependencies.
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

    /// Decide whether to report this file's uses. Omitting judgement selects
    /// all indexed sources. An empty list selects none.
    ///
    /// Args:
    /// - `path`: Checkout-relative source path.
    ///
    /// Returns:
    /// True for files included in the requested judgement scope.
    pub(super) fn reviews(&self, path: &str) -> bool {
        self.judgement
            .as_ref()
            .is_none_or(|paths| paths.iter().any(|root| Path::new(path).starts_with(root)))
    }

    /// Apply discovery rules consistently to the disk scan and overlays.
    /// Exclusions win. Directory ancestors of included roots remain traversable.
    ///
    /// Args:
    /// - `path`: Path relative to the checkout.
    /// - `dir`: True for a directory being considered for traversal.
    ///
    /// Returns:
    /// Whether to index the file or continue into the directory.
    pub(super) fn includes(&self, path: &Path, dir: bool) -> bool {
        let overlaps = |r: &Path| path.starts_with(r) || dir && r.starts_with(path);
        !self.exclude.iter().any(|r| path.starts_with(r))
            && self
                .analysis
                .as_ref()
                .is_none_or(|a| a.iter().any(|r| overlaps(r)))
            && (self.projects.is_empty() || self.roots.iter().any(|r| overlaps(&r.path)))
    }

    /// Keep import destinations across edits that cannot affect lookup. The
    /// same path still has the same module name and root kind. Reuse requires
    /// the same module set, import spellings and exports. A disk refresh must
    /// also rediscover external dependencies, even if no project file changed.
    ///
    /// Args:
    /// - `files`: Sources to update with the previous links on success.
    /// - `previous`: Linked files from the base, under the same settings.
    /// - `overlay`: Whether external files already read by the base stay fixed.
    /// - `settings`: Open options including shared declaration directories.
    ///
    /// Returns:
    /// True after restoring links. False leaves the input unchanged for full linking.
    pub(super) fn restore_links(
        &self,
        files: &mut Files,
        previous: &Files,
        overlay: bool,
        settings: &V,
    ) -> bool {
        if files.len() != previous.len()
            || !overlay
                && (!settings["search_roots"].is_null()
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
                || !dependencies::import_sites(file).eq(dependencies::import_sites(old))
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

    /// Assign module names and test status and load reachable Python
    /// declarations. Keep source paths checkout-relative. Relative dependency
    /// directories start at their project or, for shared roots, at the checkout.
    /// Configured roots may cause reads outside the checkout. No source runs.
    ///
    /// Args:
    /// - `checkout`: Canonical checkout directory.
    /// - `s`: Worker settings, including shared dependency directories.
    /// - `files`: Indexed files to name and supplement with dependencies.
    /// - `gaps`: Receives missing or inaccessible dependency diagnostics.
    /// - `pool`: Syntax cached from other live views.
    ///
    /// Returns:
    /// Success or a layout or dependency-root error. Discard partial files on error.
    pub(super) fn prepare(
        &self,
        checkout: &Path,
        s: &V,
        files: &mut Files,
        gaps: &mut Vec<V>,
        pool: &Pool,
    ) -> Result<()> {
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

    /// Give Rust files local and external crate roots without inspecting a Cargo
    /// manifest. A binary next to a library and each integration test have
    /// their own `crate::` root. The import name of a project is its name
    /// with hyphens replaced by underscores.
    ///
    /// Args:
    /// - `files`: Files whose modules already include their project prefix.
    /// - `gaps`: Receives collisions between normalized crate names.
    fn link_rust(&self, files: &mut Files, gaps: &mut Vec<V>) {
        let modules: BTreeSet<_> = files
            .iter()
            .filter(|(path, _)| path.ends_with(".rs"))
            .map(|(_, f)| f.module.clone())
            .collect();
        for (path, file) in files.iter_mut().filter(|(path, _)| path.ends_with(".rs")) {
            let f = Arc::make_mut(file);
            let (project, module) = f.module.split_once("::").unwrap_or(("", &f.module));
            let local = if f.is_test {
                f.module.as_str()
            } else {
                f.module.split('.').next().unwrap()
            };
            f.links.clear();
            f.links.insert("crate".into(), local.to_owned());
            // Within a nested module, `use child::save` can name a file
            // immediately below it. Prefer that path to a root-level module.
            for raw in f
                .facts
                .imports
                .values()
                .chain(f.facts.alternatives.values().flatten())
            {
                let Some((head, _)) = raw.split_once('.') else {
                    continue;
                };
                if head.is_empty() || matches!(head, "crate" | "std" | "core" | "alloc") {
                    continue;
                }
                let child = format!("{}.{head}", f.module);
                if modules.contains(&child) {
                    f.links.insert(head.to_owned(), child);
                }
            }
            let Some(settings) = self.projects.get(project) else {
                continue;
            };
            for name in settings
                .depends_on
                .iter()
                .chain((module == "binary" || f.is_test).then_some(&settings.name))
            {
                let root = format!("{name}::crate");
                if !modules.contains(&root) {
                    continue;
                }
                let key = name.replace('-', "_");
                let existing = f.links.entry(key.clone()).or_insert_with(|| root.clone());
                if *existing != root {
                    existing.clear();
                    gaps.push(json!({"path":path,"name":key,"cause":"ambiguous crate import"}));
                }
            }
        }
    }

    /// Bind absolute imports and qualified literals after module discovery. Prefer existing links
    /// and local modules, then try declared dependencies. Leave relative
    /// imports to the language adapter.
    ///
    /// Args:
    /// - `files`: Files to update with qualified destinations. Ambiguous links are cleared.
    /// - `gaps`: Receives a diagnostic per ambiguous project import.
    pub(super) fn link(&self, files: &mut Files, gaps: &mut Vec<V>) {
        self.link_rust(files, gaps);
        if self.projects.is_empty() {
            return;
        }
        let mut modules: Map<String, BTreeSet<String>> = Map::new();
        for file in files.values() {
            if let Some((name, m)) = file.module.split_once("::") {
                let names = modules.entry(name.to_owned()).or_default();
                names.insert(m.into());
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

/// Check whether a project could supply an import before resolving its symbol.
///
/// Args:
/// - `modules`: Module names known to the project.
/// - `name`: Absolute import, possibly ending in an exported symbol.
///
/// Returns:
/// True if the name itself or one of its dotted parents is a known module.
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
