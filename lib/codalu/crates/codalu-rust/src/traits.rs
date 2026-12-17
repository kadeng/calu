//! Classify explicit Rust `impl Trait for Type` methods into either
//! language-wide conventions or external contracts.
//!
//! Method names alone are ambiguous (`fmt` in a local trait means something
//! different from `std::fmt::Display::fmt`), so classification runs as a
//! post-pass after all local types, modules, and `use` imports in the file have
//! been collected. `#[derive(...)]` macros are not expanded and create no
//! synthetic units here.
//!
//! The split between `Unit::convention` and `Facts::external_contracts` drives
//! how `codalu-core` reviews callers:
//! - **Conventions** ([`standard`]): traits with tight language-wide contracts
//!   (formatting, comparison, hashing, cloning, iteration, operators, `Drop`,
//!   `Deref`, `Index`, `Into`/`TryInto`/`AsRef`/`AsMut`, `Borrow`/`ToOwned`)
//!   whose standard contract replaces per-caller review.
//! - **External contracts** ([`contracts`]): traits whose implementations can
//!   construct values, perform domain conversions, execute async work, do I/O,
//!   or serialize data (`Default`, `From`, `TryFrom`, `FromStr`, `Future`,
//!   `IntoFuture`, `GlobalAlloc`, `Error`, `std::io::{Read, Write}`,
//!   `std::fmt::Write`, `serde::{Serialize, Deserialize}`). Codalu records
//!   their external obligation while *still* looking up callers (such as
//!   `T::default()`, `T::from(...)`, `.parse()`, or `.await`).

use codalu_core::{Facts, join, resolve::last};

/// Match a resolved dotted trait path against the Rust standard-library traits
/// whose language-wide convention contract replaces per-caller review.
///
/// Accepts `std.*` and `core.*` paths for the recognized `iter`, `ops`, `fmt`,
/// `convert` (`Into`, `TryInto`, `AsRef`, `AsMut`), `cmp`, `borrow`, `clone`,
/// `hash`, and `string` traits, normalizing both `std.` and `core.` to a
/// canonical `std.*` ID. Bare unqualified names are matched only for traits
/// imported by the Rust prelude (`Iterator`, `IntoIterator`,
/// `DoubleEndedIterator`, `ExactSizeIterator`, `FromIterator`, `Extend`,
/// `Into`, `TryInto`, `AsRef`, `AsMut`, `PartialEq`, `Ord`, `PartialOrd`,
/// `Drop`, `Clone`, `ToOwned`, `ToString`).
///
/// `Default`, `From`, `TryFrom`, and `FromStr` are deliberately excluded here
/// and handled as external contracts in [`contracts`] so their callers are
/// still reported.
///
/// Args:
/// - `name`: Dotted trait path after file-local import expansion.
///
/// Returns:
/// Canonical `std.<module>.<Trait>` ID for a recognized convention trait, or
/// `None` otherwise.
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

/// Classify explicit trait method implementations after all local definitions
/// and `use` imports in the file are known.
///
/// For each `(index, module, raw_trait)` entry:
/// - Skips the method if the first segment of `raw_trait` matches a local
///   type, trait, or inline module in the same module (a local trait shadows a
///   same-named prelude trait), or if its import entry is ambiguous (`""`).
/// - Expands file-local imports, then checks [`standard`]: a match sets
///   `unit.convention` to `<canonical_trait>.<method>`.
/// - Otherwise checks the external-contract list (`Default`, `From`, `TryFrom`,
///   `FromStr`, `Future`, `IntoFuture`, `GlobalAlloc`, `Error`,
///   `std::io::{Read, Write}`, `std::fmt::Write`, and
///   `serde::{Serialize, Deserialize}` — note that bare `"FromStr"` is also
///   recognized alongside `std.str.FromStr`/`core.str.FromStr` when unshadowed)
///   and records `<canonical_trait>.<method>` in `facts.external_contracts`,
///   preserving caller lookup alongside the external contract obligation.
///
/// Panics if any `index` in `implementations` is out of bounds for `facts.units`.
///
/// Args:
/// - `facts`: Completed file-local [`Facts`] updated with `convention` and
///   `external_contracts` entries.
/// - `implementations`: `(unit_index, inline_module, written_trait_path)`
///   records collected while visiting `impl Trait for Type` blocks.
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
