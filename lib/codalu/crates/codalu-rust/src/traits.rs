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
/// Accepts `std.*`, `core.*`, and `alloc.*` paths for the recognized `iter`,
/// `ops`, `fmt`, `convert` (`Into`, `TryInto`, `AsRef`, `AsMut`), `cmp`,
/// `borrow`, `clone`, `hash`, and `string` traits, normalizing `std.`, `core.`,
/// and `alloc.` to a canonical `std.*` ID. Bare unqualified names are matched
/// only for traits imported by the Rust prelude (`Iterator`, `IntoIterator`,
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

/// Map a resolved dotted trait path to a canonical external-contract trait ID
/// whose obligations are recorded without suppressing per-caller lookup.
///
/// Args:
/// - `name`: Dotted trait path after file-local import and re-export expansion.
///
/// Returns:
/// Canonical external-contract trait ID, or `None` if unrecognized.
fn external_contract(name: &str) -> Option<&'static str> {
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
        "std.io.Read" => Some("std.io.Read"),
        "std.io.Write" => Some("std.io.Write"),
        "std.fmt.Write" | "core.fmt.Write" | "alloc.fmt.Write" => Some("std.fmt.Write"),
        "serde.Serialize" | "serde.ser.Serialize" => Some("serde.Serialize"),
        "serde.Deserialize" | "serde.de.Deserialize" => Some("serde.Deserialize"),
        _ => None,
    }
}

/// Resolve a written trait path within the current file through multi-hop
/// `use` aliases, inline submodules, and unambiguous external glob imports.
///
/// Returns `None` if the trait resolves to a local class/trait definition, hits
/// an ambiguous import, points outside the file via `..`, or exceeds the
/// recursion limit. When a bare trait name is not explicitly imported, checks
/// glob imports in `module` only when all of them target known external crates
/// (`std`, `core`, `alloc`, `serde`) and uniquely match a recognized trait.
///
/// Args:
/// - `facts`: File-local [`Facts`] holding imports and alternatives.
/// - `local_classes`: File-local struct, enum, and trait names.
/// - `local_modules`: File-local inline module names.
/// - `module`: File-local inline module path where lookup starts (`""` at root).
/// - `raw`: Written or partially expanded dotted trait path.
/// - `depth`: Current alias-expansion depth, capped at 16.
///
/// Returns:
/// Expanded trait path suitable for [`standard`] or [`external_contract`], or
/// `None` when shadowed locally or ambiguous.
fn resolve_trait(
    facts: &Facts,
    local_classes: &std::collections::BTreeSet<String>,
    local_modules: &std::collections::BTreeSet<String>,
    module: &str,
    raw: &str,
    depth: u8,
) -> Option<String> {
    if depth > 16 || raw.starts_with("..") {
        return None;
    }
    if let Some(local_raw) = raw.strip_prefix('.') {
        return resolve_trait(
            facts,
            local_classes,
            local_modules,
            "",
            local_raw,
            depth + 1,
        );
    }
    let (first, rest) = raw.split_once('.').unwrap_or((raw, ""));
    let key = join(module, first);
    if local_classes.contains(&key) {
        return None;
    }
    if let Some(dest) = facts.imports.get(&key) {
        if dest.is_empty() {
            return None;
        }
        let next = join(dest, rest);
        if next.starts_with('.') {
            return resolve_trait(facts, local_classes, local_modules, "", &next, depth + 1);
        }
        let head = next.split('.').next().unwrap_or("");
        let next_key = join(module, head);
        if local_modules.contains(&next_key) || facts.imports.contains_key(&next_key) {
            return resolve_trait(
                facts,
                local_classes,
                local_modules,
                module,
                &next,
                depth + 1,
            );
        }
        return Some(next);
    }
    if !rest.is_empty() && local_modules.contains(&key) {
        return resolve_trait(facts, local_classes, local_modules, &key, rest, depth + 1);
    }
    if rest.is_empty() {
        let glob_key = join(module, "*");
        let globs: Vec<&str> = match facts.imports.get(&glob_key) {
            Some(dest) if !dest.is_empty() => vec![dest.as_str()],
            Some(_) => facts
                .alternatives
                .get(&glob_key)
                .map(|v| v.iter().map(String::as_str).collect())
                .unwrap_or_default(),
            None => vec![],
        };
        if !globs.is_empty() {
            let mut candidates = Vec::new();
            for glob in globs {
                let prefix = glob.strip_suffix(".*").unwrap_or(glob);
                if !matches!(
                    prefix.split('.').next(),
                    Some("std" | "core" | "alloc" | "serde")
                ) {
                    // A project-local or unknown glob could supply a custom trait shadowing prelude.
                    return None;
                }
                let candidate = join(prefix, raw);
                if standard(&candidate).is_some() || external_contract(&candidate).is_some() {
                    candidates.push(candidate);
                }
            }
            if candidates.len() == 1 {
                return candidates.into_iter().next();
            }
            if candidates.len() > 1 {
                return None;
            }
        }
    }
    Some(raw.to_owned())
}

/// Classify explicit trait method implementations after all local definitions
/// and `use` imports in the file are known.
///
/// For each `(index, module, raw_trait)` entry:
/// - Skips the method if the trait resolves to a local type, trait, or
///   ambiguous import in the file (a local trait shadows a same-named prelude
///   trait).
/// - Expands file-local imports (multi-hop within the file, inline module
///   re-exports, and unambiguous external glob imports), then checks
///   [`standard`]: a match sets `unit.convention` to `<canonical_trait>.<method>`.
/// - Otherwise checks [`external_contract`] (`Default`, `From`, `TryFrom`,
///   `std::str::FromStr`, `Future`, `IntoFuture`, `GlobalAlloc`, `Error`,
///   `std::io::{Read, Write}`, `std::fmt::Write`, and
///   `serde::{Serialize, Deserialize}`) and records `<canonical_trait>.<method>`
///   in `facts.external_contracts`, preserving caller lookup alongside the
///   external contract obligation. Only prelude traits match bare names without
///   an import; `FromStr` requires an import or qualified `std`/`core` path.
///
/// Panics if any `index` in `implementations` is out of bounds for `facts.units`.
///
/// Args:
/// - `facts`: Completed file-local [`Facts`] updated with `convention` and
///   `external_contracts` entries.
/// - `implementations`: `(unit_index, inline_module, written_trait_path)`
///   records collected while visiting `impl Trait for Type` blocks.
pub(super) fn contracts(facts: &mut Facts, implementations: Vec<(usize, String, String)>) {
    let mut local_classes = std::collections::BTreeSet::new();
    let mut local_modules = std::collections::BTreeSet::new();
    for u in &facts.units {
        match u.kind {
            "class" => {
                local_classes.insert(u.name.clone());
            }
            "module" if !u.name.is_empty() => {
                local_modules.insert(u.name.clone());
            }
            _ => {}
        }
    }
    for (index, module, raw) in implementations {
        let Some(name) = resolve_trait(facts, &local_classes, &local_modules, &module, &raw, 0)
        else {
            continue;
        };
        let unit = &mut facts.units[index];
        let method = last(&unit.name);
        if let Some(trait_id) = standard(&name) {
            unit.convention = Some(join(&trait_id, method));
            continue;
        }
        let Some(contract) = external_contract(&name) else {
            continue;
        };
        facts
            .external_contracts
            .insert(unit.name.clone(), join(contract, method));
    }
}
