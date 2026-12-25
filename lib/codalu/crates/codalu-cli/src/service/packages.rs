//! Name the modules of Kotlin and Java files and connect their packages.
//!
//! Such a file belongs to the package its header names, wherever it lies. Every file of the
//! package sees the others' top-level names, and `import a.b.*` opens another package. So a
//! file's names depend on the headers of all files, and this happens for a whole view.

use crate::protocol::Project;
use codalu_core::resolve::Files;
use std::collections::{BTreeMap as Map, BTreeSet};
use std::sync::Arc;

/// Give each Kotlin and Java file its module name.
///
/// The name is package and file name (`codalu_kotlin::module`, `codalu_java::module`). Several files can have the
/// same one: one `Platform.kt` per target of a multiplatform project, one `Main.kt` per
/// Gradle module. Each of them gets its directory added, so that none hides the other. A file
/// at the top has none.
///
/// Args:
/// - `files`: Files of one project. Only `module` of Kotlin and Java files is changed.
pub(super) fn name_modules(files: &mut Files) {
    let mut names: Map<String, Vec<String>> = Map::new();
    for (path, file) in files.iter() {
        if file.language.is_jvm() {
            let package = file.facts.scoping.as_ref().map_or("", |s| &s.package);
            let name = if file.language.is_kotlin() {
                codalu_kotlin::module(path, package)
            } else {
                codalu_java::module(path, package)
            };
            names.entry(name).or_default().push(path.clone());
        }
    }
    for (name, paths) in names {
        let shared = paths.len() > 1;
        for path in paths {
            let mut name = name.clone();
            if shared && let Some((directory, _)) = path.rsplit_once('/') {
                let plain = |c: char| if c.is_alphanumeric() { c } else { '-' };
                name = format!(
                    "{name}@{}",
                    directory.chars().map(plain).collect::<String>()
                );
            }
            let file = files.get_mut(&path).unwrap();
            if file.module != name {
                Arc::make_mut(file).module = name;
            }
        }
    }
}

/// List the qualified names a Kotlin or Java file declares at its top level.
///
/// Args:
/// - `file`: The file.
///
/// Returns:
/// Package and name of each declaration, without a project prefix.
pub(super) fn declared_names(
    file: &codalu_core::resolve::File,
) -> impl Iterator<Item = String> + '_ {
    let package = file.facts.scoping.as_ref().map(|s| s.package.as_str());
    let units = package.into_iter().flat_map(|package| {
        let units = file.facts.units.iter().skip(1);
        units.map(move |unit| (package, codalu_core::resolve::last(&unit.name), &unit.name))
    });
    units
        .filter(|(_, _, full)| !full.contains('.'))
        .map(|(package, name, _)| codalu_core::join(package, name))
}

/// Set which packages each Kotlin or Java file sees, and in a multi-project layout which project an
/// import means.
///
/// Without projects all files share one set of packages. With them, a file sees its own
/// project's part of a package together with the parts in the projects it depends on. An
/// import goes to the one that declares the name, its own project first.
///
/// Args:
/// - `projects`: Configured projects, empty without them.
/// - `files`: Files with their final module names. `namespaces` and `links` of these files
///   are replaced.
pub(super) fn link(projects: &Map<String, Project>, files: &mut Files) {
    let mut declared: Map<String, BTreeSet<String>> = Map::new();
    if !projects.is_empty() {
        for file in files.values() {
            if let Some((project, _)) = file.module.split_once("::") {
                let names = declared.entry(project.to_owned()).or_default();
                names.extend(declared_names(file));
            }
        }
    }
    for file in files.values_mut() {
        let Some(scoping) = &file.facts.scoping else {
            continue;
        };
        let own = file.module.split_once("::").map(|p| p.0.to_owned());
        let depends_on = own.iter().filter_map(|own| projects.get(own));
        let visible: Vec<String> = own
            .iter()
            .chain(depends_on.flat_map(|project| &project.depends_on))
            .map(|project| format!("{project}::"))
            .collect();
        let everywhere = |package: &str| {
            if visible.is_empty() {
                vec![package.to_owned()]
            } else {
                visible.iter().map(|p| format!("{p}{package}")).collect()
            }
        };
        let imports = file.facts.imports.values();
        let raws = || {
            imports
                .clone()
                .chain(file.facts.alternatives.values().flatten())
                .filter(|raw| !raw.is_empty())
        };
        let opened = raws().filter_map(|raw| raw.strip_suffix(".*"));
        let mut namespaces = vec![everywhere(&scoping.package)];
        let opened: Vec<String> = opened.flat_map(everywhere).collect();
        if !opened.is_empty() {
            namespaces.push(opened);
        }
        let mut links = Map::new();
        for raw in raws().filter(|_| !visible.is_empty()) {
            // `a.b.Outer.Inner` is declared if `a.b.Outer` is.
            let holder = visible.iter().find(|project| {
                let names = declared.get(project.trim_end_matches(':'));
                names.is_some_and(|names| {
                    let mut name = raw.as_str();
                    loop {
                        if names.contains(name) {
                            return true;
                        }
                        match name.rsplit_once('.') {
                            Some((outer, _)) => name = outer,
                            None => return false,
                        }
                    }
                })
            });
            if let Some(project) = holder {
                links.insert(raw.clone(), format!("{project}{raw}"));
            }
        }
        if file.namespaces != namespaces || file.links != links {
            let file = Arc::make_mut(file);
            file.namespaces = namespaces;
            file.links = links;
        }
    }
}
