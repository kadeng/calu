//! Recognize explicit implementations of standard and library contracts.
//!
//! The method name alone says very little. `fmt` in a local trait and
//! `std::fmt::Display::fmt` impose different obligations. Resolve file-local
//! imports after visiting the file so a later alias can identify the trait.
//! Derives don't provide a method body here and create no synthetic unit.

use codalu_core::{Facts, join, resolve::last};

/// Identify the standard trait behind a written Rust path. Only traits
/// normally supplied by the prelude qualify through a bare identifier.
///
/// Args:
/// - `name`: Dotted trait path after local import expansion.
///
/// Returns:
/// The canonical standard-library path, or `None` for an unrecognized path.
fn standard(name: &str) -> Option<String> {
    let path = name
        .strip_prefix("std.")
        .or_else(|| name.strip_prefix("core."));
    let canonical = match path {
        Some(path) => {
            let (module, item) = path.rsplit_once('.')?;
            let known = match module {
                "iter" => matches!(
                    item,
                    "Iterator"
                        | "IntoIterator"
                        | "DoubleEndedIterator"
                        | "ExactSizeIterator"
                        | "FromIterator"
                        | "Extend"
                        | "Sum"
                        | "Product"
                ),
                "ops" => matches!(
                    item,
                    "Drop"
                        | "Deref"
                        | "DerefMut"
                        | "Index"
                        | "IndexMut"
                        | "Neg"
                        | "Not"
                        | "Add"
                        | "AddAssign"
                        | "Sub"
                        | "SubAssign"
                        | "Mul"
                        | "MulAssign"
                        | "Div"
                        | "DivAssign"
                        | "Rem"
                        | "RemAssign"
                        | "BitOr"
                        | "BitOrAssign"
                        | "BitAnd"
                        | "BitAndAssign"
                        | "BitXor"
                        | "BitXorAssign"
                        | "Shl"
                        | "ShlAssign"
                        | "Shr"
                        | "ShrAssign"
                ),
                "fmt" => matches!(
                    item,
                    "Display"
                        | "Debug"
                        | "Binary"
                        | "Octal"
                        | "LowerHex"
                        | "UpperHex"
                        | "LowerExp"
                        | "UpperExp"
                        | "Pointer"
                ),
                "convert" => matches!(item, "Into" | "TryInto" | "AsRef" | "AsMut"),
                "cmp" => matches!(item, "PartialEq" | "Ord" | "PartialOrd"),
                "borrow" => matches!(item, "Borrow" | "BorrowMut" | "ToOwned"),
                _ => matches!(path, "clone.Clone" | "hash.Hash" | "string.ToString"),
            };
            if !known {
                return None;
            }
            path.to_owned()
        }
        None => match name {
            "Iterator"
            | "IntoIterator"
            | "DoubleEndedIterator"
            | "ExactSizeIterator"
            | "FromIterator"
            | "Extend" => join("iter", name),
            "Into" | "TryInto" | "AsRef" | "AsMut" => join("convert", name),
            "PartialEq" | "Ord" | "PartialOrd" => join("cmp", name),
            "Drop" => "ops.Drop".into(),
            "Clone" => "clone.Clone".into(),
            "ToOwned" => "borrow.ToOwned".into(),
            "ToString" => "string.ToString".into(),
            _ => return None,
        },
    };
    Some(join("std", &canonical))
}

/// Classify explicit trait methods after all local definitions and imports
/// are available. A local trait wins over its same-named prelude counterpart.
/// A future can perform arbitrary work, so its contract doesn't replace
/// lookup of the places that await it.
///
/// Args:
/// - `facts`: Completed Rust syntax to receive the method obligations.
/// - `implementations`: Unit index, enclosing inline module and written trait path for each method.
pub(super) fn contracts(facts: &mut Facts, implementations: Vec<(usize, String, String)>) {
    let local: std::collections::BTreeSet<_> = facts
        .units
        .iter()
        .filter(|u| matches!(u.kind, "class" | "module"))
        .map(|u| u.name.clone())
        .collect();
    for (index, module, raw) in implementations {
        let (first, rest) = raw.split_once('.').unwrap_or((&raw, ""));
        let key = join(&module, first);
        if local.contains(&key) {
            continue;
        }
        let name = match facts.imports.get(&key) {
            Some(dest) if dest.is_empty() => continue,
            Some(dest) => join(dest, rest),
            None => raw,
        };
        let unit = &mut facts.units[index];
        let method = last(&unit.name);
        if let Some(trait_id) = standard(&name) {
            unit.convention = Some(join(&trait_id, method));
            continue;
        }
        let contract = match name.as_str() {
            "Default" | "std.default.Default" | "core.default.Default" => "std.default.Default",
            "From" | "std.convert.From" | "core.convert.From" => "std.convert.From",
            "TryFrom" | "std.convert.TryFrom" | "core.convert.TryFrom" => "std.convert.TryFrom",
            "FromStr" | "std.str.FromStr" | "core.str.FromStr" => "std.str.FromStr",
            "Future" | "std.future.Future" | "core.future.Future" => "std.future.Future",
            "IntoFuture" | "std.future.IntoFuture" | "core.future.IntoFuture" => {
                "std.future.IntoFuture"
            }
            "std.alloc.GlobalAlloc" | "core.alloc.GlobalAlloc" => "std.alloc.GlobalAlloc",
            "std.error.Error" | "core.error.Error" => "std.error.Error",
            "std.io.Read" | "std.io.Write" | "std.fmt.Write" | "serde.Serialize"
            | "serde.Deserialize" => &name,
            _ => continue,
        };
        facts
            .external_contracts
            .insert(unit.name.clone(), join(contract, method));
    }
}
