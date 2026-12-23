//! Post-link classification of external Rust `impl Trait for Type` contracts.
//!
//! Runs inside [`super::View::link_impls`] after cross-file imports, re-exports, and
//! glob imports have been linked so local/project traits always take precedence over
//! standard-library prelude traits, and cross-file `pub use std::fmt::Display` re-exports
//! classify identically to direct imports.
//!
//! Splits recognized external traits into:
//! - **Conventions** (`RustTraitContract::Convention`): language-wide contracts
//!   (formatting, comparison, hashing, cloning, iteration, operators, `Drop`, `Deref`,
//!   `Index`, `Into`/`TryInto`/`AsRef`/`AsMut`, `Borrow`/`ToOwned`) whose standard
//!   contract replaces per-caller review.
//! - **External contracts** (`RustTraitContract::External`): traits whose implementations
//!   construct values, convert domain data, run async tasks, perform I/O, or serialize
//!   (`Default`, `From`, `TryFrom`, `FromStr`, `Future`, `IntoFuture`, `GlobalAlloc`,
//!   `Error`, `std::io::{Read, Write}`, `std::fmt::Write`, `serde::{Serialize, Deserialize}`),
//!   recording an external obligation while still surfacing callers.

use super::{File, View, join};

/// Classification of an external (non-indexed) Rust trait implemented by a method.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum RustTraitContract {
    /// Language-wide standard convention (`std.<mod>.<Trait>`).
    Convention(String),
    /// External contract that still surfaces callers (`std.default.Default`, `serde.Serialize`, etc.).
    External(&'static str),
}

/// Match a resolved dotted trait path against Rust standard-library convention traits.
///
/// Normalizes `std.`, `core.`, and `alloc.` prefixes to `std.*`. Bare names match only
/// traits imported by the Rust standard prelude.
///
/// Args:
/// - `name`: Expanded dotted trait path (not an indexed project definition).
///
/// Returns:
/// Canonical `std.<module>.<Trait>` ID when recognized as a convention trait, else `None`.
pub(super) fn standard_convention(name: &str) -> Option<String> {
    let path = name
        .strip_prefix("std.")
        .or_else(|| name.strip_prefix("core."))
        .or_else(|| name.strip_prefix("alloc."));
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

/// Match a resolved dotted trait path against external contracts whose callers must still
/// be surfaced alongside an external obligation.
///
/// Args:
/// - `name`: Expanded dotted trait path (not an indexed project definition).
///
/// Returns:
/// Canonical external trait contract ID when recognized, else `None`.
pub(super) fn external_contract(name: &str) -> Option<&'static str> {
    match name {
        "Default" | "std.default.Default" | "core.default.Default" => Some("std.default.Default"),
        "From" | "std.convert.From" | "core.convert.From" => Some("std.convert.From"),
        "TryFrom" | "std.convert.TryFrom" | "core.convert.TryFrom" => Some("std.convert.TryFrom"),
        "std.str.FromStr" | "core.str.FromStr" => Some("std.str.FromStr"),
        "Future" | "std.future.Future" | "core.future.Future" => Some("std.future.Future"),
        "IntoFuture" | "std.future.IntoFuture" | "core.future.IntoFuture" => {
            Some("std.future.IntoFuture")
        }
        "std.alloc.GlobalAlloc" | "core.alloc.GlobalAlloc" | "alloc.alloc.GlobalAlloc" => {
            Some("std.alloc.GlobalAlloc")
        }
        "std.error.Error" | "core.error.Error" => Some("std.error.Error"),
        "std.io.Read" | "std.io.prelude.Read" => Some("std.io.Read"),
        "std.io.Write" | "std.io.prelude.Write" => Some("std.io.Write"),
        "std.fmt.Write" | "core.fmt.Write" | "alloc.fmt.Write" => Some("std.fmt.Write"),
        "serde.Serialize" | "serde.ser.Serialize" => Some("serde.Serialize"),
        "serde.Deserialize" | "serde.de.Deserialize" => Some("serde.Deserialize"),
        _ => None,
    }
}

/// Classify the trait of an `impl Trait for Type` as a standard convention or an external
/// contract, if it is one.
///
/// A `trait_id` that names an indexed project declaration is never classified. Otherwise
/// `trait_id` itself is matched first, unless it is ambiguous (`"?"`). When that gives nothing
/// and `raw_trait` is a bare name, the name is looked up under the glob imports visible in
/// `scope`, up to the enclosing module, and, if none of them supplies it, among the traits
/// known by their bare name, such as those of the prelude. This lookup finds nothing if
///
/// - a definition or alias of that name is visible there, or no glob import is,
/// - one of the globs is not rooted in `std`, `core`, `alloc` or `serde`, because such a glob
///   could supply a trait of its own, or
/// - the globs supply several contracts of that name.
///
/// Args:
/// - `view`: Snapshot whose `defs` and `globs` tables are already populated.
/// - `file`: Rust file containing the `impl` block.
/// - `scope`: File-local lexical scope enclosing the `impl` block.
/// - `raw_trait`: Written trait path before resolution.
/// - `trait_id`: Resolved trait ID produced by `View::resolve_name`.
///
/// Returns:
/// The standard convention or external contract that `trait_id` names, or the only one the
/// glob imports supply for `raw_trait`, or the one its bare name stands for when they supply
/// none; `None` when there is none or the globs supply several.
pub(super) fn classify(
    view: &View,
    file: &File,
    scope: &str,
    raw_trait: &str,
    trait_id: &str,
) -> Option<RustTraitContract> {
    if view.defs.contains_key(trait_id) {
        return None;
    }
    if trait_id != "?" {
        if let Some(conv) = standard_convention(trait_id) {
            return Some(RustTraitContract::Convention(conv));
        }
        if let Some(ext) = external_contract(trait_id) {
            return Some(RustTraitContract::External(ext));
        }
        // `relative_in` prefixes unlinked external crate paths (like `serde::Serialize`)
        // with the current crate root in case they refer to a local submodule. When no
        // local module with that head exists in `view.defs`, strip the crate-root prefix
        // so external crate contracts (such as `serde::{Serialize, Deserialize}`) match.
        let crate_root = file.links.get("crate").map_or("crate", String::as_str);
        if let Some(stripped) = trait_id
            .strip_prefix(crate_root)
            .and_then(|s| s.strip_prefix('.'))
        {
            let head = stripped.split('.').next().unwrap_or("");
            if !view.defs.contains_key(&join(crate_root, head))
                && let Some(ext) = external_contract(stripped)
            {
                return Some(RustTraitContract::External(ext));
            }
        }
    }
    if raw_trait.contains('.') {
        return None;
    }
    // If `raw_trait` is directly shadowed by an ambiguous local alias or binding in
    // `scope` (rather than unresolved because of an unindexed glob), do not guess from globs.
    let mut cur = scope;
    let mut globs = Vec::new();
    loop {
        let local_id = join(&file.module, &join(cur, raw_trait));
        if view.defs.contains_key(&local_id) || view.aliases.contains_key(&local_id) {
            return None;
        }
        if let Some(entries) = view.globs.get(&join(&file.module, &join(cur, "*"))) {
            globs.extend(entries.iter().map(String::as_str));
        }
        if cur.is_empty()
            || view
                .unit(&join(&file.module, cur))
                .is_some_and(|u| u.kind == "module")
        {
            break;
        }
        cur = super::parent(cur);
    }
    if globs.is_empty() {
        return None;
    }
    let crate_root = file.links.get("crate").map_or("crate", String::as_str);
    let mut matches = Vec::new();
    for prefix in globs {
        let normalized = prefix
            .strip_prefix(crate_root)
            .and_then(|s| s.strip_prefix('.'))
            .filter(|s| {
                let h = s.split('.').next().unwrap_or("");
                h == "serde" && !view.defs.contains_key(&join(crate_root, h))
            })
            .unwrap_or(prefix);
        let head = normalized.split('.').next().unwrap_or("");
        if !matches!(head, "std" | "core" | "alloc" | "serde") {
            // A project-local or third-party glob could supply a custom trait shadowing prelude.
            return None;
        }
        let candidate = join(normalized, raw_trait);
        if let Some(conv) = standard_convention(&candidate) {
            let entry = RustTraitContract::Convention(conv);
            if !matches.contains(&entry) {
                matches.push(entry);
            }
        } else if let Some(ext) = external_contract(&candidate) {
            let entry = RustTraitContract::External(ext);
            if !matches.contains(&entry) {
                matches.push(entry);
            }
        }
    }
    match matches.len() {
        // No glob in scope supplies the name, so it means the prelude's trait, if there is one.
        0 => standard_convention(raw_trait)
            .map(RustTraitContract::Convention)
            .or_else(|| external_contract(raw_trait).map(RustTraitContract::External)),
        1 => matches.pop(),
        _ => None,
    }
}
