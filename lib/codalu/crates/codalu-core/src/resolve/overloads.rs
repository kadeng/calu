//! Tell overloads apart by the types of the arguments, as a Java compiler does.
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
//! An overload is out if one argument never fits, or if another overload is nearer in every
//! argument. Before that, a Java compiler tries three rounds: first without putting numbers into
//! objects, then with that, and only then the methods that take any number of arguments. The
//! costs are far enough apart to tell the rounds.
//!
//! All this needs types that are known for certain. Everything else stays in.

use super::types::scoping::is_final;
use super::types::{self, scoping as scoped_types};
use super::{File, Site, View, bare, join, last, parent};
use crate::Language;
use crate::jvm::{is_platform_type, is_top_type};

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

/// Find the primitive type of a box, and the other way round.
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

/// The way in which a call can take an overload.
struct Match {
    /// One rating for each argument.
    fits: Vec<Fit>,
    /// True if the overload takes any number of arguments and gets none for them.
    is_empty_tail: bool,
}

impl Match {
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
                && (is_top_type(bare(from)) || is_final(f, a) || is_platform_type(bare(from)));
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

    /// Rate all arguments of a call for one overload.
    ///
    /// Args:
    /// - `f`: File of the call.
    /// - `args`: Types of each argument. An argument with several can have any of them.
    /// - `id`: The overload.
    ///
    /// Returns:
    /// The ratings, or `None` if the overload doesn't take that many arguments.
    fn match_of(&self, f: &File, args: &[Vec<String>], id: &str) -> Option<Match> {
        let (path, i) = self.defs.get(id)?;
        let file = &self.files[path];
        let unit = &file.facts.units[*i];
        let shape = unit.call_shape.as_ref()?;
        let is_variadic = shape.max_pos.is_none();
        let fixed = shape.min_pos as usize;
        if args.len() < fixed || !is_variadic && args.len() > fixed {
            return None;
        }
        let rate = |arg: &[String], wanted: &str| {
            let fits: Vec<Fit> = arg.iter().map(|ty| self.fit(f, ty, wanted)).collect();
            match fits.as_slice() {
                [] => Fit::Open,
                [only] => *only,
                many if many.iter().all(|fit| *fit == Fit::Never) => Fit::Never,
                _ => Fit::Open,
            }
        };
        let mut fits = vec![];
        for (i, arg) in args.iter().enumerate() {
            let (_, written) = unit.params.get(i).or(unit.params.last())?;
            let wanted = self.declared(file, &unit.name, written);
            let [wanted] = wanted.as_slice() else {
                fits.push(Fit::Open);
                continue;
            };
            if !is_variadic || i < fixed {
                fits.push(rate(arg, wanted));
                continue;
            }
            let one = match rate(arg, wanted) {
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
            is_empty_tail: is_variadic && args.len() == fixed,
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
    /// True only for a Java call with an argument that the overload does not take, or for which
    /// another overload of the class is nearer in every argument.
    pub(super) fn is_other_overload(&self, f: &File, s: &Site, declared: &str, on: &str) -> bool {
        if f.language != Language::Java || s.args.is_empty() {
            return false;
        }
        let owners = self.ancestors(on);
        let others = || {
            owners
                .iter()
                .flat_map(|owner| self.variants(&join(owner, last(declared))))
                .filter(|id| id != declared)
        };
        let scope = f.facts.scope_name(s.scope);
        let args: Vec<Vec<String>> = s
            .args
            .iter()
            .map(|arg| self.static_types(f, scope, arg).unwrap_or_default())
            .collect();
        let Some(own) = self.match_of(f, &args, declared) else {
            return false;
        };
        if own.fits.contains(&Fit::Never) {
            return true;
        }
        let Some((own_round, own)) = own.costs() else {
            return false;
        };
        others().any(|id| {
            let other = self.match_of(f, &args, &id);
            other
                .and_then(|other| other.costs())
                .is_some_and(|(round, other)| {
                    round < own_round
                        || round == own_round
                            && other != own
                            && other.iter().zip(&own).all(|(a, b)| a <= b)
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

    /// Numbers convert upwards only, boxes to nothing but their own number, and nothing becomes
    /// a string.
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
