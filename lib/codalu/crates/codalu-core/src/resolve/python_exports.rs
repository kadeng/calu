//! Match Python clients to native declarations by their exported spelling.
//!
//! A Python client can load an extension dynamically, or import a local
//! module with the very same name. The binding library tells us what to
//! search for. Leave the decision about registration to the reviewer.

use super::{Map, SiteKind, View, last};
use crate::{PythonExport, PythonOperation};

/// Public names and aliases for one target in the two snapshots.
/// A name can change how it's used, for example from getter to setter.
#[derive(Default)]
pub(super) struct PythonNames<'a> {
    names: Map<&'a str, Vec<&'a PythonExport>>,
}

impl View {
    /// Find export metadata belonging to this exact declaration in this view.
    ///
    /// Args:
    /// - `id`: Fully qualified implementation ID.
    ///
    /// Returns:
    /// The binding library's Python name and operation, if declared.
    fn python_export(&self, id: &str) -> Option<&PythonExport> {
        let (path, index) = self.defs.get(id)?;
        let facts = &self.files[path].facts;
        facts.python_exports.get(&facts.units[*index].name)
    }

    /// Include aliases of the exported name, even when the extension has no
    /// Python stub. Keep the previous spelling searchable after an export edit.
    ///
    /// Args:
    /// - `id`: Implementation under review.
    /// - `other`: Companion snapshot of the same checkout.
    ///
    /// Returns:
    /// Names to search in Python files of this view. Empty for ordinary code.
    pub(super) fn python_names<'a>(&'a self, id: &str, other: &'a Self) -> PythonNames<'a> {
        let mut result = PythonNames::default();
        for export in [self.python_export(id), other.python_export(id)]
            .into_iter()
            .flatten()
        {
            let entries = result.names.entry(&export.name).or_default();
            if entries.contains(&export) {
                continue;
            }
            entries.push(export);
            for (dest, aliases) in self.spellings.iter() {
                if last(dest) == export.name {
                    for alias in aliases {
                        result.names.entry(alias).or_default().push(export);
                    }
                }
            }
        }
        result
    }
}

impl<'a> PythonNames<'a> {
    /// Choose the names to search for in a client file. A native helper such
    /// as `create` may have a different spelling in Python.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of the possible caller.
    ///
    /// Returns:
    /// The exported names and aliases for Python files, or no override.
    pub(super) fn in_file(&self, path: &str) -> Option<impl Iterator<Item = &'a str> + '_> {
        (!self.names.is_empty() && (path.ends_with(".py") || path.ends_with(".pyi")))
            .then(|| self.names.keys().copied())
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
