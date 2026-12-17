//! Match Python clients to native declarations by their exported spelling.
//!
//! A Python client can load an extension dynamically, or import a local
//! module with the very same name. The binding library tells us what to
//! search for. Leave the decision about registration to the reviewer.

use super::{Map, SiteKind, View, join, last};
use crate::{PythonExport, PythonOperation};
use std::borrow::Cow;

/// Public names and aliases for one target in the two snapshots.
/// A name can change how it's used, for example from getter to setter.
#[derive(Default)]
pub(super) struct PythonNames {
    names: Map<String, Vec<PythonExport>>,
}

impl View {
    /// Find the `#[pyclass]` export metadata for the owning type of a `#[pymethods]` method.
    ///
    /// Args:
    /// - `id`: Fully qualified method ID inside a `#[pymethods]` impl block.
    ///
    /// Returns:
    /// Owning class export when the declaring type carries `#[pyclass]`, otherwise `None`.
    pub(crate) fn python_class_export(&self, id: &str) -> Option<&PythonExport> {
        let owner = self.declaring_type(id);
        if owner == id {
            return None;
        }
        let (owner_path, owner_idx) = self.defs.get(owner)?;
        let facts = &self.files[owner_path].facts;
        let export = facts.python_exports.get(&facts.units[*owner_idx].name)?;
        (export.operation == PythonOperation::Class).then_some(export)
    }

    /// Find export metadata belonging to this exact declaration in this view.
    /// For cross-file PyO3 `#[new]` constructors, resolve the owning `#[pyclass]`
    /// through linked `impl_owners` so a renamed class supplies the Python name.
    ///
    /// Args:
    /// - `id`: Fully qualified implementation ID.
    ///
    /// Returns:
    /// The binding library's Python name and operation, if declared.
    pub(crate) fn python_export(&self, id: &str) -> Option<Cow<'_, PythonExport>> {
        let (path, index) = self.defs.get(id)?;
        let facts = &self.files[path].facts;
        let export = facts.python_exports.get(&facts.units[*index].name)?;
        if export.operation == PythonOperation::Constructor
            && let Some(class_export) = self.python_class_export(id)
            && class_export.name != export.name
        {
            let mut resolved = export.clone();
            resolved.name.clone_from(&class_export.name);
            return Some(Cow::Owned(resolved));
        }
        Some(Cow::Borrowed(export))
    }

    /// Return a file's Python exports with cross-file PyO3 constructor names resolved.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of the indexed file.
    ///
    /// Returns:
    /// File-local declaration ID to resolved Python export metadata.
    pub fn file_python_exports(&self, path: &str) -> Map<String, PythonExport> {
        let Some(file) = self.files.get(path) else {
            return Map::new();
        };
        file.facts
            .python_exports
            .iter()
            .map(|(local, raw)| {
                let id = join(&file.module, local);
                let resolved = self
                    .python_export(&id)
                    .map_or_else(|| raw.clone(), Cow::into_owned);
                (local.clone(), resolved)
            })
            .collect()
    }

    /// Include aliases of the exported name, even when the extension has no
    /// Python stub. Keep the previous spelling searchable after an export edit.
    /// For PyO3 `__call__` methods, also include the owning `#[pyclass]` name so
    /// selector-first Operation lookups find Python constructions and references.
    ///
    /// Args:
    /// - `id`: Implementation under review.
    /// - `other`: Companion snapshot of the same checkout.
    ///
    /// Returns:
    /// Names to search in Python and config files of this view. Empty for ordinary code.
    pub(super) fn python_names(&self, id: &str, other: &Self) -> PythonNames {
        let mut result = PythonNames::default();
        let mut add = |export: PythonExport| {
            let entries = result.names.entry(export.name.clone()).or_default();
            if entries.contains(&export) {
                return;
            }
            entries.push(export.clone());
            for (dest, aliases) in self.spellings.iter() {
                if last(dest) == export.name {
                    for alias in aliases {
                        result
                            .names
                            .entry(alias.clone())
                            .or_default()
                            .push(export.clone());
                    }
                }
            }
        };
        for view in [self, other] {
            if let Some(export) = view.python_export(id) {
                let export = export.into_owned();
                let is_call =
                    export.operation == PythonOperation::Callable && export.name == "__call__";
                add(export);
                if is_call && let Some(class_export) = view.python_class_export(id) {
                    add(class_export.clone());
                }
            }
        }
        result
    }
}

impl PythonNames {
    /// Choose the names to search for in a client or configuration file. A native
    /// helper such as `create` may have a different spelling in Python or Hydra YAML.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of the possible caller.
    ///
    /// Returns:
    /// The exported names and aliases for Python and config files, or no override.
    pub(super) fn in_file(&self, path: &str) -> Option<impl Iterator<Item = &str> + '_> {
        let eligible = path.ends_with(".py")
            || path.ends_with(".pyi")
            || path.ends_with(".yaml")
            || path.ends_with(".yml")
            || path.ends_with(".json")
            || path.ends_with(".xml");
        (!self.names.is_empty() && eligible).then(|| self.names.keys().map(String::as_str))
    }

    /// Check that a Python operation could use this export. An alias introduced
    /// elsewhere in the checkout needs matching local import evidence or an
    /// ambiguous destination. A new class name can refer to the class itself
    /// even where no constructor would run.
    ///
    /// Args:
    /// - `expression`: Spelling used at the site.
    /// - `direct`: Destination after following this site's imports and aliases.
    /// - `kind`: Original syntax of the Python use.
    ///
    /// Returns:
    /// Matching export and review operation, or no candidate for this site.
    pub(super) fn candidate(
        &self,
        expression: &str,
        direct: &str,
        kind: SiteKind,
    ) -> Option<(&PythonExport, SiteKind)> {
        let spelling = last(expression);
        for export in self.names.get(spelling)? {
            if spelling != export.name && last(direct) != export.name && direct != "?" {
                continue;
            }
            let operation = match (export.operation, kind) {
                (_, SiteKind::Text | SiteKind::Lookup | SiteKind::NameInText) => kind,
                (PythonOperation::Class | PythonOperation::Constructor, SiteKind::Call) => {
                    SiteKind::Construct
                }
                (PythonOperation::Constructor, _) => continue,
                (PythonOperation::Getter, SiteKind::Read)
                | (PythonOperation::Setter, SiteKind::Write) => kind,
                (PythonOperation::Getter | PythonOperation::Setter, _) => continue,
                (_, SiteKind::Write | SiteKind::Delete) => continue,
                (_, SiteKind::Alias) => SiteKind::Import,
                (_, SiteKind::Receiver) => SiteKind::Reference,
                _ => kind,
            };
            return Some((export, operation));
        }
        None
    }
}
