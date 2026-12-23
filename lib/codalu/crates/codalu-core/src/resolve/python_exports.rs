//! Match Python and configuration callers to native declarations (e.g. PyO3 in Rust)
//! by their exported Python spelling.
//!
//! A Python client can load a compiled extension dynamically or import a pure-Python
//! module with the same name. Native binding metadata (`PythonExport`) tells impact
//! queries which Python spellings and operations to search for; sites stay `unknown`
//! (unless proven to resolve to a pure-Python definition) so a reviewer can verify
//! whether the extension module is actually loaded there.

use super::{Map, Set, SiteKind, View, join, last, unscoped};
use crate::{PythonExport, PythonOperation};
use std::borrow::Cow;

/// Exported Python names and checkout-wide import aliases gathered for one native target
/// across two snapshots.
///
/// Storing a list per spelling handles edits where the same Python name changes operation
/// (for example from a getter to a setter) or maps to multiple aliases.
#[derive(Default)]
pub(super) struct PythonNames {
    /// Exported spelling or alias basename to the candidate [`PythonExport`] metadata entries.
    names: Map<String, Vec<PythonExport>>,
    /// Qualified alias paths (e.g. `ext.exported_name`) that expand to this target, each both
    /// with and without its project prefix.
    aliased_qualified: Set<String>,
    /// Python class names exported by this target or its owning `#[pyclass]`.
    class_names: Set<String>,
}

impl View {
    /// Find the `#[pyclass]` export metadata for the owning type of a `#[pymethods]` method.
    ///
    /// Args:
    /// - `id`: Fully qualified method ID inside a `#[pymethods]` impl block.
    ///
    /// Returns:
    /// The owning class's [`PythonExport`] when its declaring type exports a
    /// [`PythonOperation::Class`], otherwise `None`.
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

    /// Find resolved Python export metadata for `id` in this view.
    ///
    /// A PyO3 `#[pymethods]` block containing `#[new]` can live in a different file from
    /// `#[pyclass(name = "...")]`, so the file-local adapter only knows the Rust struct name.
    /// For [`PythonOperation::Constructor`], this looks up the linked owning class via
    /// `python_class_export` (`impl_owners`) and substitutes any renamed Python class name.
    ///
    /// Args:
    /// - `id`: Fully qualified declaration ID.
    ///
    /// Returns:
    /// Borrowed or reconciled [`PythonExport`] metadata if `id` is exported to Python.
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

    /// Return all Python exports declared in `path`, with cross-file constructor class
    /// renames reconciled against their owning `#[pyclass]`.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of the indexed file.
    ///
    /// Returns:
    /// Map from file-local declaration name to resolved [`PythonExport`], or empty if
    /// `path` is not in this view.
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

    /// Build the Python and config search spellings for `id` across both `self` and `other`.
    ///
    /// Checking both snapshots keeps the previous exported spelling searchable after a rename.
    /// Aliases from `self.spellings` are included even when the native extension has no `.pyi`
    /// stub (and verified locally in [`PythonNames::candidate`]). For a `__call__` callable
    /// method, the owning `#[pyclass]` export is also included so Python construction and
    /// reference sites for that callable class are found.
    ///
    /// Args:
    /// - `id`: Target declaration ID under review.
    /// - `other`: Companion snapshot of the same checkout (or `self` for a single-view query).
    ///
    /// Returns:
    /// [`PythonNames`] for Python and config files. Its spellings and class names are empty
    /// when `id` has no Python export in either view.
    pub(super) fn python_names(&self, id: &str, other: &Self) -> PythonNames {
        let mut result = PythonNames::default();
        let mut add = |export: PythonExport| {
            if matches!(
                export.operation,
                PythonOperation::Class | PythonOperation::Constructor
            ) {
                result.class_names.insert(export.name.clone());
            }
            let entries = result.names.entry(export.name.clone()).or_default();
            if entries.contains(&export) {
                return;
            }
            entries.push(export.clone());
            for (dest, aliases) in self.spellings.iter() {
                if last(dest) == export.name {
                    for alias in aliases {
                        let alias_entries = result.names.entry(alias.clone()).or_default();
                        if !alias_entries.contains(&export) {
                            alias_entries.push(export.clone());
                        }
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
        for view in [self, other] {
            for alias_key in view.aliases.keys() {
                if view.expand(alias_key) == id {
                    result
                        .aliased_qualified
                        .insert(unscoped(alias_key).to_owned());
                    result.aliased_qualified.insert(alias_key.clone());
                    if let Some(export) = view.python_export(id).map(Cow::into_owned) {
                        let alias_entries =
                            result.names.entry(last(alias_key).to_owned()).or_default();
                        if !alias_entries.contains(&export) {
                            alias_entries.push(export);
                        }
                    }
                }
            }
        }
        result
    }
}

impl PythonNames {
    /// Return exported Python class names associated with this target (class, constructor, or `__call__`).
    ///
    /// Returns:
    /// Borrowed set of Python class names exported for this native target.
    pub(super) fn class_names(&self) -> &Set<String> {
        &self.class_names
    }

    /// Return all exported spellings and alias basenames tracked for this native target.
    ///
    /// Returns:
    /// Iterator over Python spellings and alias names.
    pub(super) fn spellings(&self) -> impl Iterator<Item = &str> + '_ {
        self.names.keys().map(String::as_str)
    }

    /// Return the exported spellings to search in `path`, if this target is a Python export
    /// and `path` is a Python or configuration file (`.py`, `.pyi`, `.yaml`, `.yml`, `.json`, `.xml`).
    ///
    /// Native symbols often carry a different spelling in Python or Hydra/YAML config than in
    /// Rust, so impact scanning uses these names instead of the native identifier in those files.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of the candidate caller file.
    ///
    /// Returns:
    /// Iterator over exported spellings and aliases, or `None` for non-eligible files or non-exports.
    pub(super) fn in_file(&self, path: &str) -> Option<impl Iterator<Item = &str> + '_> {
        let eligible = path.ends_with(".py")
            || path.ends_with(".pyi")
            || path.ends_with(".yaml")
            || path.ends_with(".yml")
            || path.ends_with(".json")
            || path.ends_with(".xml");
        (!self.names.is_empty() && eligible).then(|| self.names.keys().map(String::as_str))
    }

    /// Test whether a Python or config site is compatible with any recorded export for `expression`,
    /// and map its syntax kind to the review operation.
    ///
    /// Operation filtering:
    /// - `Text`, `Lookup`, and `NameInText` pass through for any export operation.
    /// - `Class` and `Constructor` map `Call` to [`SiteKind::Construct`]. `Constructor` also maps
    ///   `Reference` to [`SiteKind::Select`], because a class that is only named does not invoke
    ///   `#[new]` there, and ignores the remaining kinds.
    /// - `Getter` matches only `Read`; `Setter` matches only `Write`.
    /// - `Class` and `Callable` ignore `Write` and `Delete`; `Alias` maps to `Import` and
    ///   `Receiver` maps to `Reference`.
    ///
    /// Args:
    /// - `expression`: Written expression at the candidate site.
    /// - `direct`: Destination after resolving this site's local imports and aliases.
    /// - `kind`: Original [`SiteKind`] recorded by the adapter.
    ///
    /// Returns:
    /// First matching `(export, refined_site_kind)`, or `None` if no export applies.
    pub(super) fn candidate(
        &self,
        expression: &str,
        direct: &str,
        kind: SiteKind,
    ) -> Option<(&PythonExport, SiteKind)> {
        let spelling = last(expression);
        for export in self.names.get(spelling)? {
            // `python_names` gathers aliases from across the whole checkout. If this site
            // matched via an alias spelling rather than `export.name` itself, require the
            // site's own import resolution to point at `export.name` (or be ambiguous `"?"`)
            // so unrelated uses of that alias name in other files are not flagged.
            if spelling != export.name
                && last(direct) != export.name
                && direct != "?"
                && !self.aliased_qualified.contains(direct)
            {
                continue;
            }
            let operation = match (export.operation, kind) {
                (_, SiteKind::Text | SiteKind::Lookup | SiteKind::NameInText) => kind,
                (PythonOperation::Class | PythonOperation::Constructor, SiteKind::Call) => {
                    SiteKind::Construct
                }
                (PythonOperation::Constructor, SiteKind::Reference) => SiteKind::Select,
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
