//! Tell overloads apart by the types of the arguments, as a compiler of Java or C# does.
//!
//! `print(int)` and `print(String)` take the same number of arguments, so a call of one looks
//! like a call of the other until the types are compared:
//!
//! | The argument | and a parameter | Answer |
//! |---|---|---|
//! | `"a"` | `int` | [`Fit::Never`]: the call can't mean this overload |
//! | `1` | `long` | [`Fit::Cost`]: possible, and `int` is nearer |
//! | a value of unknown type | anything | [`Fit::Open`] |
//!
//! An overload is out if one argument never fits, or if another overload is at least as near in
//! every argument and nearer in one. Before that, a Java compiler tries three rounds: first
//! without putting numbers into objects, then with that, and only then the methods that take any
//! number of arguments. The costs are far enough apart to tell the rounds. C# has one round.
//! There a method of the class itself comes before every one of a base class, and an overriding
//! one counts as the base's.
//!
//! All this needs types that are known for certain. Everything else stays in.

use super::calls::{ParsedArg, parse_call_arg};
use super::scoping::{accepts, is_top_type};
use super::types::scoping::{is_final, platform_type};
use super::types::{self, scoping as scoped_types};
use super::{File, Site, View, bare, join, last, parent};
use crate::{Language, Visibility};

/// Numeric types, each of which converts to those after it.
const NUMBERS: [&str; 6] = ["byte", "short", "int", "long", "float", "double"];

/// Cost of taking an argument as an `Object`.
const TOP: u32 = 500;

/// Cost of putting a primitive value into an object, or of taking it out.
const BOXING: u32 = 10_000;

/// Cost of taking an argument as one of any number.
const VARIADIC: u32 = 1_000_000;

/// Package that the library tables give a container whose exact class they don't know.
const SOME_LIBRARY: &str = "library.";

/// How well an argument goes with a parameter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Fit {
    /// The compiler accepts it. Of two overloads the one with the lower costs is meant.
    Cost(u32),
    /// The types don't tell.
    Open,
    /// The compiler refuses it.
    Never,
}

/// Find the primitive type that a type name stands for, as itself or as its box.
///
/// Args:
/// - `ty`: Bare type name.
///
/// Returns:
/// The primitive type and whether `ty` is the box, or `None` for every other type.
fn primitive(ty: &str) -> Option<(&'static str, bool)> {
    let name = ty.strip_prefix("java.lang.").unwrap_or(ty);
    Some(match name {
        "byte" => ("byte", false),
        "short" => ("short", false),
        "int" => ("int", false),
        "long" => ("long", false),
        "float" => ("float", false),
        "double" => ("double", false),
        "char" => ("char", false),
        "boolean" => ("boolean", false),
        "Byte" => ("byte", true),
        "Short" => ("short", true),
        "Integer" => ("int", true),
        "Long" => ("long", true),
        "Float" => ("float", true),
        "Double" => ("double", true),
        "Character" => ("char", true),
        "Boolean" => ("boolean", true),
        _ => return None,
    })
}

/// Rate an argument whose type is a number, a character or a boolean.
///
/// Args:
/// - `from`: The argument's primitive type.
/// - `is_box`: True if the argument is an object of the type's box.
/// - `to`: Bare parameter type without an indexed declaration.
///
/// Returns:
/// The rating.
fn fit_primitive(from: &str, is_box: bool, to: &str) -> Fit {
    if let Some((target, wants_box)) = primitive(to) {
        let boxing = if is_box == wants_box { 0 } else { BOXING };
        if from == target {
            return Fit::Cost(boxing);
        }
        // `Long` takes no `int`, and an `int` is no `Long`.
        if wants_box {
            return Fit::Never;
        }
        let place = |ty: &str| NUMBERS.iter().position(|&number| number == ty);
        // A character converts to `int` and everything after it.
        let start = if from == "char" { Some(1) } else { place(from) };
        return match (start, place(target)) {
            (Some(start), Some(end)) if start < end => Fit::Cost(boxing + (end - start) as u32),
            _ => Fit::Never,
        };
    }
    let boxing = if is_box { 0 } else { BOXING };
    match last(to) {
        "Number" if !matches!(from, "char" | "boolean") => Fit::Cost(boxing + 10),
        "Comparable" | "Serializable" | "Constable" => Fit::Cost(boxing + 20),
        _ if is_top_type(to) => Fit::Cost(boxing + TOP),
        _ if is_certain(to) => Fit::Never,
        _ => Fit::Open,
    }
}

/// Give a C# type the name that its keyword has.
///
/// Args:
/// - `ty`: Bare resolved name of a library type.
///
/// Returns:
/// `int` for `System.Int32`, and the name without `System` for a type without a keyword.
fn csharp_name(ty: &str) -> &str {
    let name = ty.strip_prefix("System.").unwrap_or(ty);
    match name {
        "Boolean" => "bool",
        "Byte" => "byte",
        "SByte" => "sbyte",
        "Int16" => "short",
        "UInt16" => "ushort",
        "Int32" => "int",
        "UInt32" => "uint",
        "Int64" => "long",
        "UInt64" => "ulong",
        "Single" => "float",
        "Double" => "double",
        "Decimal" => "decimal",
        "Char" => "char",
        "String" => "string",
        "Object" => "object",
        _ => name,
    }
}

/// List what a C# number, character or boolean converts to by itself.
///
/// Args:
/// - `ty`: Keyword of the type.
///
/// Returns:
/// The types, the nearest first. `None` for a type that is no such value.
fn csharp_conversions(ty: &str) -> Option<&'static [&'static str]> {
    Some(match ty {
        "sbyte" => &["short", "int", "long", "float", "double", "decimal"],
        "byte" => &[
            "short", "ushort", "int", "uint", "long", "ulong", "float", "double", "decimal",
        ],
        "short" => &["int", "long", "float", "double", "decimal"],
        "ushort" => &["int", "uint", "long", "ulong", "float", "double", "decimal"],
        // A constant converts to the shorter ones too, if it fits.
        "int" => &[
            "long", "float", "double", "decimal", "uint", "ulong", "short", "ushort", "byte",
            "sbyte",
        ],
        "uint" => &["long", "ulong", "float", "double", "decimal"],
        "long" => &["float", "double", "decimal", "ulong"],
        "ulong" => &["float", "double", "decimal"],
        "char" => &[
            "ushort", "int", "uint", "long", "ulong", "float", "double", "decimal",
        ],
        "float" => &["double"],
        "double" | "decimal" | "bool" => &[],
        _ => return None,
    })
}

/// Check whether a type name says for certain which library type is meant.
///
/// Args:
/// - `ty`: Bare resolved name without an indexed declaration.
///
/// Returns:
/// False for a name without a package, which can be a class nobody indexed, and for a container
/// of an unknown class.
fn is_certain(ty: &str) -> bool {
    ty.contains('.') && !ty.starts_with(SOME_LIBRARY)
        || matches!(ty, "String" | "Array" | "Class" | "fun")
        || is_top_type(ty)
        || primitive(ty).is_some()
}

/// Name of an argument, if the call writes one, and its types.
type Argument<'a> = (Option<&'a str>, Vec<String>);

/// The way in which a call can take an overload.
struct Match {
    /// One rating for each argument.
    fits: Vec<Fit>,
    /// Resolved type that each argument is given for, or `None` where that is not certain.
    wanted: Vec<Option<String>>,
    /// True if the overload takes any number of arguments and gets none for them.
    is_empty_tail: bool,
    /// True if the overload takes an argument as its own type parameter.
    is_generic: bool,
    /// True if the call gives fewer arguments than the overload has parameters.
    leaves_out: bool,
}

impl Match {
    /// Check whether a C# compiler takes this overload before another one.
    ///
    /// Args:
    /// - `other`: The rating of the other overload for the same arguments.
    ///
    /// Returns:
    /// True if no argument fits worse here and one fits better. If all are given for the same
    /// types, true if only the other overload is generic, or else only the other one has
    /// parameters that the call leaves out. An argument of unknown type says nothing against that
    /// where both overloads want the same type.
    fn is_nearer(&self, other: &Self) -> bool {
        let mut is_better = false;
        let mut is_alike = true;
        for i in 0..self.fits.len() {
            if self.wanted[i].is_some() && self.wanted[i] == other.wanted[i] {
                continue;
            }
            match (self.fits[i], other.fits[i]) {
                (Fit::Cost(own), Fit::Cost(theirs)) if own <= theirs => {
                    is_better |= own < theirs;
                    is_alike &= own == 0 && theirs == 0;
                }
                _ => return false,
            }
        }
        let rank = |of: &Self| (of.is_generic, of.leaves_out);
        !self.fits.contains(&Fit::Never) && (is_better || is_alike && rank(self) < rank(other))
    }

    /// Read the costs if all are known.
    ///
    /// Returns:
    /// The number of the round in which a compiler takes the overload, and the cost of each
    /// argument.
    fn costs(&self) -> Option<(u8, Vec<u32>)> {
        let costs = self.fits.iter().map(|fit| match fit {
            Fit::Cost(cost) => Some(*cost),
            _ => None,
        });
        let costs = costs.collect::<Option<Vec<u32>>>()?;
        let most = costs.iter().copied().max().unwrap_or(0);
        let round = if self.is_empty_tail || most >= VARIADIC {
            3
        } else if most >= BOXING {
            2
        } else {
            1
        };
        Some((round, costs))
    }
}

impl View {
    /// Rate an argument of one type for a parameter.
    ///
    /// Args:
    /// - `f`: File of the call, whose language knows the library's types.
    /// - `from`: Resolved type of the argument.
    /// - `to`: Resolved type of the parameter.
    ///
    /// Returns:
    /// The rating.
    fn fit(&self, f: &File, from: &str, to: &str) -> Fit {
        if scoped_types::is_unknown(from) || scoped_types::is_unknown(to) {
            return Fit::Open;
        }
        if f.language == Language::CSharp {
            return self.fit_csharp(f, from, to);
        }
        let short = |ty| {
            let ty = bare(ty);
            ty.strip_prefix("java.lang.").unwrap_or(ty)
        };
        let is_project = |ty: &str| self.bases.contains_key(ty);
        let (a, b) = (short(from), short(to));
        let (knows_a, knows_b) = (is_certain(bare(from)), is_certain(bare(to)));
        let is_value = |ty: &str| primitive(ty).is_some_and(|(_, is_box)| !is_box);
        if a == "Nothing" {
            return if is_value(b) { Fit::Never } else { Fit::Open };
        }
        if let Some((number, is_box)) = primitive(a) {
            let is_other = is_project(b);
            return if is_other {
                Fit::Never
            } else {
                fit_primitive(number, is_box, bare(to))
            };
        }
        if is_project(a) {
            if let Some(steps) = self.ancestors(a).iter().position(|class| class == b) {
                return Fit::Cost(steps as u32);
            }
            return match b {
                _ if is_top_type(bare(to)) => Fit::Cost(TOP),
                _ if is_project(b) || matches!(b, "String" | "Array" | "Class") => Fit::Never,
                _ if primitive(b).is_some() => Fit::Never,
                _ => Fit::Open,
            };
        }
        if is_project(b) {
            // A function literal can be an interface of the project.
            let is_other = a != "fun"
                && knows_a
                && (is_top_type(bare(from)) || is_final(f, a) || platform_type(f, bare(from)));
            return if is_other { Fit::Never } else { Fit::Open };
        }
        if a == "Array"
            && b == "Array"
            && let (Some((_, x)), Some((_, y))) = (types::generic(from), types::generic(to))
        {
            return match self.fit(f, x, y) {
                _ if x == y => Fit::Cost(0),
                // `int[]` is no `long[]` and no `Object[]`.
                _ if is_value(x) || is_value(y) => Fit::Never,
                fit => fit,
            };
        }
        if !knows_a || !knows_b {
            return Fit::Open;
        }
        if a == b {
            return Fit::Cost(0);
        }
        if is_top_type(bare(to)) {
            return Fit::Cost(TOP);
        }
        if is_top_type(bare(from)) {
            return Fit::Never;
        }
        if a == "fun" {
            let is_other = is_final(f, b);
            return if is_other { Fit::Never } else { Fit::Open };
        }
        if last(a) == last(b) {
            return Fit::Cost(0);
        }
        let known = f
            .facts
            .scoping
            .as_ref()
            .and_then(|s| (s.supertypes)(last(a)));
        match known {
            Some(above) => match above.iter().position(|name| *name == last(b)) {
                Some(steps) => Fit::Cost(10 + steps as u32),
                None => Fit::Never,
            },
            // Nothing derives from a final type, and a value of one is no other class.
            None if is_final(f, b) => Fit::Never,
            None => Fit::Open,
        }
    }

    /// Rate an argument of one type for a parameter in C#.
    ///
    /// Args:
    /// - `f`: File of the call.
    /// - `from`: Resolved type of the argument.
    /// - `to`: Resolved type of the parameter.
    ///
    /// Returns:
    /// The rating. A type of the project that defines conversions leaves it open.
    fn fit_csharp(&self, f: &File, from: &str, to: &str) -> Fit {
        let (a, b) = (csharp_name(bare(from)), csharp_name(bare(to)));
        let is_project = |ty: &str| self.bases.contains_key(bare(ty));
        let inner = |ty| types::generic(ty).map(|(_, inner)| inner.to_owned());
        let converts =
            |ty: &str| is_project(ty) && !self.variants(&join(bare(ty), "op_Implicit")).is_empty();
        if a == "Nothing" || a == "fun" || b == "fun" || converts(from) || converts(to) {
            return Fit::Open;
        }
        let is_top = is_top_type(b);
        if is_top_type(a) {
            // `dynamic` is an unknown type, and nothing else converts from `object`.
            return if is_top { Fit::Cost(0) } else { Fit::Never };
        }
        if a == "Nullable" {
            // `int?` converts to no `int`.
            return match (inner(from), inner(to)) {
                (Some(x), Some(y)) if b == "Nullable" => self.fit(f, &x, &y),
                _ if is_top => Fit::Cost(TOP),
                _ if is_final(f, b) || is_project(to) => Fit::Never,
                _ => Fit::Open,
            };
        }
        if b == "Nullable" {
            return match inner(to).map(|ty| self.fit(f, from, &ty)) {
                Some(Fit::Cost(cost)) => Fit::Cost(cost + 5),
                fit => fit.unwrap_or(Fit::Open),
            };
        }
        if is_project(from) {
            return match self
                .ancestors(bare(from))
                .iter()
                .position(|c| c == bare(to))
            {
                Some(steps) => Fit::Cost(steps as u32),
                None if is_top => Fit::Cost(TOP),
                None if is_project(to) || is_final(f, b) => Fit::Never,
                None => Fit::Open,
            };
        }
        if let Some(wider) = csharp_conversions(a) {
            if a == b {
                return Fit::Cost(0);
            }
            if let Some(steps) = wider.iter().position(|ty| *ty == b) {
                return Fit::Cost(1 + steps as u32);
            }
            // The constant 0 converts to every enum.
            let is_enum = |ty: &str| self.ancestors(ty).iter().any(|c| c == "System.Enum");
            let to_enum = a == "int" && is_enum(bare(to));
            // Few library types take a number or character: the interfaces of all numbers, and
            // those that define a conversion.
            let is_other_library = platform_type(f, bare(to))
                && !b.starts_with('I')
                && !matches!(
                    b,
                    "ValueType" | "Memory" | "ReadOnlyMemory" | "Span" | "ReadOnlySpan"
                )
                && f.facts
                    .scoping
                    .as_ref()
                    .is_some_and(|s| (s.implicit_package)(b).is_some());
            return match b {
                _ if is_top => Fit::Cost(TOP),
                _ if csharp_conversions(b).is_some() => Fit::Never,
                _ if is_final(f, b) || is_other_library => Fit::Never,
                _ if is_project(to) && !to_enum => Fit::Never,
                _ => Fit::Open,
            };
        }
        if a == "Array" && b == "Array" {
            return match (inner(from), inner(to)) {
                (Some(x), Some(y)) if x == y => Fit::Cost(0),
                (Some(x), Some(y)) => {
                    let is_value = |ty: &str| csharp_conversions(csharp_name(bare(ty))).is_some();
                    let fit = self.fit(f, &x, &y);
                    // `int[]` is no `long[]` and no `object[]`.
                    let is_other = (is_value(&x) || is_value(&y)) && fit != Fit::Open;
                    if is_other { Fit::Never } else { fit }
                }
                _ => Fit::Open,
            };
        }
        let is_known = |ty: &str| {
            let name = bare(ty);
            platform_type(f, name) || is_final(f, name)
        };
        if !is_known(from) {
            return Fit::Open;
        }
        if is_top {
            return Fit::Cost(TOP);
        }
        if is_project(to) || csharp_conversions(b).is_some() {
            return if is_final(f, a) || is_project(to) {
                Fit::Never
            } else {
                Fit::Open
            };
        }
        if !is_known(to) {
            return Fit::Open;
        }
        if a == b {
            return Fit::Cost(0);
        }
        if (a, b) == ("DateTime", "DateTimeOffset") {
            return Fit::Cost(20);
        }
        let known = f.facts.scoping.as_ref().and_then(|s| (s.supertypes)(a));
        match known.map(|above| above.iter().position(|name| *name == b)) {
            Some(Some(steps)) => Fit::Cost(10 + steps as u32),
            // A string converts to a `ReadOnlySpan<char>`.
            Some(None) if b.ends_with("Span") => Fit::Open,
            Some(None) => Fit::Never,
            None if is_final(f, b) && is_final(f, a) => Fit::Never,
            None => Fit::Open,
        }
    }

    /// Rate all arguments of a call for one overload.
    ///
    /// Args:
    /// - `f`: File of the call.
    /// - `args`: Name, if one is written, and types of each argument. An argument with several
    ///   types can have any of them.
    /// - `id`: The overload.
    /// - `is_inferred`: True if the call writes no type arguments.
    ///
    /// Returns:
    /// The ratings, or `None` if the overload doesn't take these arguments.
    fn match_of(
        &self,
        f: &File,
        args: &[Argument<'_>],
        id: &str,
        is_inferred: bool,
    ) -> Option<Match> {
        let (path, i) = self.defs.get(id)?;
        let file = &self.files[path];
        let unit = &file.facts.units[*i];
        let shape = unit.call_shape.as_ref()?;
        let is_variadic = shape.max_pos.is_none();
        // Only C# code can leave out a parameter with a default value.
        let (fixed, least, most) = if f.language == Language::CSharp {
            let all = unit.params.len();
            let fixed = all - usize::from(is_variadic && all > 0);
            (fixed, shape.min_pos as usize, all)
        } else {
            let fixed = shape.min_pos as usize;
            (fixed, fixed, fixed)
        };
        if args.len() < least || !is_variadic && args.len() > most {
            return None;
        }
        let rate = |arg: &[String], wanted: &str| {
            // `count ?? 0` has the type `int` twice.
            let different = arg
                .iter()
                .enumerate()
                .filter(|(i, ty)| !arg[..*i].contains(ty));
            let fits: Vec<Fit> = different.map(|(_, ty)| self.fit(f, ty, wanted)).collect();
            match fits.as_slice() {
                [] => Fit::Open,
                [only] => *only,
                many if many.iter().all(|fit| *fit == Fit::Never) => Fit::Never,
                _ => Fit::Open,
            }
        };
        let mut fits = vec![];
        let mut kinds = vec![];
        let mut is_generic = false;
        for (i, (name, arg)) in args.iter().enumerate() {
            let i = match name {
                Some(name) => unit.params.iter().position(|(own, _)| own == name)?,
                None => i,
            };
            let (_, written) = unit.params.get(i).or(unit.params.last())?;
            // `T value` in C# takes the argument's own type, if only this argument gives `T`.
            let is_free = is_inferred
                && f.language == Language::CSharp
                && file
                    .facts
                    .type_bounds
                    .get(&join(&unit.name, written))
                    .is_some_and(|bound| bound == "?")
                && unit.params.iter().filter(|(_, ty)| ty == written).count() == 1;
            if is_free {
                is_generic = true;
                kinds.push(None);
                let is_known = matches!(rate(arg, "System.Object"), Fit::Cost(_));
                let cost = u32::from(is_variadic && i >= fixed);
                fits.push(if is_known { Fit::Cost(cost) } else { Fit::Open });
                continue;
            }
            let wanted = self.declared(file, &unit.name, written);
            let is_one = !is_variadic || i < fixed;
            kinds.push(match wanted.as_slice() {
                [only] if is_one && !scoped_types::is_unknown(only) => Some(only.clone()),
                _ => None,
            });
            let [wanted] = wanted.as_slice() else {
                fits.push(Fit::Open);
                continue;
            };
            if is_one {
                fits.push(rate(arg, wanted));
                continue;
            }
            let one = match rate(arg, wanted) {
                Fit::Cost(cost) if f.language == Language::CSharp => Fit::Cost(cost + 1),
                Fit::Cost(cost) => Fit::Cost(VARIADIC + cost),
                fit => fit,
            };
            // The last argument can be the whole array.
            let all = if args.len() == unit.params.len() {
                rate(arg, &format!("Array[{wanted}]"))
            } else {
                Fit::Never
            };
            fits.push(match (all, one) {
                (Fit::Never, one) => one,
                (all, Fit::Never) => all,
                (Fit::Cost(all), Fit::Cost(_)) => Fit::Cost(all),
                _ => Fit::Open,
            });
        }
        Some(Match {
            fits,
            wanted: kinds,
            is_empty_tail: is_variadic && args.len() <= fixed,
            is_generic,
            leaves_out: args.len() < unit.params.len(),
        })
    }

    /// Check whether a call can't mean an overload, by the types of its arguments.
    ///
    /// Args:
    /// - `f`: File of the call.
    /// - `s`: The call.
    /// - `declared`: The method or constructor the call would mean.
    /// - `on`: Qualified ID of the class whose object the method is called on.
    ///
    /// Returns:
    /// True only for a Java or C# call with an argument that the overload does not take, or for
    /// which the compiler takes another overload first. In Java that is one of an earlier round,
    /// or one of the same round that is at least as near in every argument and nearer in one. In
    /// C# `Match::is_nearer` decides.
    pub(super) fn is_other_overload(&self, f: &File, s: &Site, declared: &str, on: &str) -> bool {
        let is_csharp = f.language == Language::CSharp;
        if !is_csharp && f.language != Language::Java || s.args.is_empty() {
            return false;
        }
        let owners = self.ancestors(on);
        let home = parent(declared);
        let says_override = |id: &str| self.unit(id).is_some_and(|u| u.declared.overrides);
        let receiver = |id: &str| self.unit(id).and_then(|u| u.declared.receiver.clone());
        let scope = f.facts.scope_name(s.scope);
        let accepts = |id: &String| {
            let args = s.args.iter().map(|arg| arg.as_str());
            self.unit(id).is_some_and(|u| accepts(f, s, u, args))
        };
        // An overload that the calling code cannot name is none for the compiler.
        let visibility = |id: &str| self.unit(id).map(|u| u.declared.visibility);
        let can_name = |id: &String| {
            self.can_name(f, scope, id)
                || matches!(
                    visibility(id),
                    Some(Visibility::Package | Visibility::PackageOrSubclasses)
                ) && visibility(id) == visibility(declared)
        };
        let comes_first = |id: &String| {
            // A method of a base class, also one that is overridden here, comes later. Extension
            // methods of other types are none of these overloads.
            !is_csharp
                || accepts(id)
                    && (!says_override(id) || says_override(declared))
                    && receiver(id) == receiver(declared)
                    && !self.ancestors(home)[1..]
                        .iter()
                        .any(|base| base == parent(id) && !self.is_same_class(base, home))
        };
        let others = || {
            owners
                .iter()
                .flat_map(|owner| self.variants(&join(owner, last(declared))))
                .filter(|id| id != declared && comes_first(id) && can_name(id))
        };
        let args: Vec<Argument<'_>> = s
            .args
            .iter()
            .map(|arg| {
                let (name, value) = match parse_call_arg(f.language, arg) {
                    ParsedArg::Keyword(name, value) => (Some(name), value),
                    ParsedArg::Positional(value) | ParsedArg::Spread(value) => (None, value),
                };
                (name, self.static_types(f, scope, value).unwrap_or_default())
            })
            .collect();
        let is_inferred = s.qualifier.is_none();
        let Some(own) = self.match_of(f, &args, declared, is_inferred) else {
            return false;
        };
        if own.fits.contains(&Fit::Never) {
            return true;
        }
        if is_csharp {
            // C# has one round.
            return others().any(|id| {
                let other = self.match_of(f, &args, &id, is_inferred);
                other.is_some_and(|other| other.is_nearer(&own))
            });
        }
        let Some((own_round, own)) = own.costs() else {
            return false;
        };
        others().any(|id| {
            let other = self.match_of(f, &args, &id, is_inferred);
            other
                .and_then(|other| other.costs())
                .is_some_and(|(round, other)| {
                    let is_as_near = other.iter().zip(&own).all(|(a, b)| a <= b);
                    round < own_round || round == own_round && other != own && is_as_near
                })
        })
    }

    /// Find the declarations of a member that a call can mean by the types it is called on.
    ///
    /// Args:
    /// - `target`: The queried member, which may be in a subclass.
    /// - `on`: Resolved types of the object.
    ///
    /// Returns:
    /// Each declaration with the class it was found from. Empty if one of the types leaves it
    /// open.
    pub(super) fn declarations_on(&self, target: &str, on: &[String]) -> Vec<(String, String)> {
        let mut out = vec![];
        for ty in on {
            let class = bare(ty);
            let found = if self.bases.contains_key(class) {
                self.run_by(class, target)
            } else {
                vec![]
            };
            if found.is_empty() {
                return vec![];
            }
            out.extend(found.into_iter().map(|id| (id, class.to_owned())));
        }
        out
    }

    /// Check whether a call can't mean a method or constructor, wherever it finds it.
    ///
    /// Args:
    /// - `f`: File of the call.
    /// - `s`: The call.
    /// - `target`: The queried method or constructor.
    /// - `on`: Resolved types of the object it is called on. Empty for a constructor.
    ///
    /// Returns:
    /// True if the arguments fit none of the declarations through which the call can reach the
    /// target. A subclass's method runs if they fit the one of the base class.
    pub(super) fn has_other_arguments(
        &self,
        f: &File,
        s: &Site,
        target: &str,
        on: &[String],
    ) -> bool {
        if on.is_empty() {
            return self.is_other_overload(f, s, target, parent(target));
        }
        let declarations = self.declarations_on(target, on);
        !declarations.is_empty()
            && declarations
                .iter()
                .all(|(id, class)| self.is_other_overload(f, s, id, class))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Numbers convert upwards only, also out of a box. A number goes into no box but its own,
    /// and nothing becomes a string.
    #[test]
    fn primitive_values_fit_as_in_java() {
        assert_eq!(fit_primitive("int", false, "int"), Fit::Cost(0));
        assert_eq!(fit_primitive("int", false, "long"), Fit::Cost(1));
        assert_eq!(fit_primitive("long", false, "int"), Fit::Never);
        assert_eq!(fit_primitive("char", false, "int"), Fit::Cost(1));
        assert_eq!(fit_primitive("char", false, "short"), Fit::Never);
        assert_eq!(fit_primitive("boolean", false, "int"), Fit::Never);
        assert_eq!(fit_primitive("int", false, "Integer"), Fit::Cost(BOXING));
        assert_eq!(fit_primitive("int", false, "Long"), Fit::Never);
        assert_eq!(fit_primitive("int", true, "long"), Fit::Cost(BOXING + 1));
        assert_eq!(fit_primitive("int", false, "String"), Fit::Never);
        assert_eq!(fit_primitive("int", false, "Any"), Fit::Cost(BOXING + TOP));
        assert_eq!(fit_primitive("int", false, "T"), Fit::Open);
        assert_eq!(fit_primitive("int", false, "java.util.List"), Fit::Never);
    }
}
