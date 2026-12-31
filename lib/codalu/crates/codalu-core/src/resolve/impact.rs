//! Impact queries, member dispatch, and candidate site classification for [`View`].
//!
//! Splits query planning ([`View::plan_impact`]), per-file candidate prefiltering
//! ([`View::relevant_files_for_types`], [`View::impact_file`]), receiver dispatch
//! ([`View::dispatch_member`], [`View::lacks`], [`View::super_dispatch`]), and site
//! classification ([`View::classify_member_site`], [`View::classify_site`]) out of
//! `resolve.rs` so core snapshot assembly and query execution stay navigable.

use super::{
    File, Map, Set, Site, SiteKind, Unit, View, Witness, bare, calls, indexed_path, join, last,
    matches_target, parent, python_builtin, python_exception, python_exports, relative_in,
    transfers, types, unscoped,
};
use crate::{Access, Language, LocalKind};
use rayon::prelude::*;
use serde_json::{Value, json};

pub(super) mod scoping;
mod settle;
pub use settle::{Meaning, Origin};

impl View {
    /// Check whether the indexed hierarchy can exclude a member (matching `is_static`).
    /// Dynamic fallbacks, open protocols, Rust external blanket impls, and unresolved
    /// providers prevent exclusion. So does a field named `m`, because it could hold the
    /// target function, unless its type says it never holds one (`field_is_plain_value`).
    ///
    /// Args:
    /// - `k`: Candidate receiver type.
    /// - `m`: Bare member spelling.
    /// - `want_static`: Whether the queried target is a class-only static member.
    ///
    /// Returns:
    /// True only when every known provider and base can be checked and lacks the member.
    fn lacks(&self, k: &str, m: &str, want_static: bool) -> bool {
        if self.protocols.contains(k) {
            return false;
        }
        if self
            .defs
            .get(k)
            .is_some_and(|(p, _)| self.files[p].language.is_rust())
            && self.external_blanket_methods.contains(m)
        {
            return false;
        }
        self.providers.get(k).is_some_and(|providers| {
            providers.iter().all(|c| {
                // Ambiguous Rust multi-trait collision (`aliases[member] == ""`) means
                // multiple trait impls provide `m`, so `c` definitely does not lack it.
                if self.aliases.get(&join(c, m)).is_some_and(String::is_empty) {
                    return false;
                }
                let has_matching = self
                    .member(c, m)
                    .is_some_and(|id| self.unit(&id).is_some_and(|u| u.is_static == want_static));
                !has_matching
                    && self.ancestors(c).iter().all(|base| {
                        if matches!(
                            base.as_str(),
                            "object" | "builtins.object" | "typing.Generic" | "typing.Protocol"
                        ) {
                            return true;
                        }
                        self.defs.get(base).is_some_and(|(path, i)| {
                            let file = &self.files[path];
                            let u = &file.facts.units[*i];
                            u.kind == "class"
                                && !file.facts.dynamic.contains(&u.name)
                                && (!file.facts.types.contains_key(&join(&u.name, m))
                                    || self.field_is_plain_value(file, &u.name, m))
                        })
                    })
            })
        })
    }

    /// Check that a field of a class can't hold a function, by its recorded types.
    ///
    /// `place.line` with `line: int` reads a number, so it isn't the method `Row.line` of
    /// another class. A field that may hold a function gives no such proof: `Callable`,
    /// `Any`, a type variable, a protocol, or a type Codalu hasn't read, which may be an
    /// alias of one of those. A field only ever set to `None` tells nothing either, because
    /// code elsewhere may fill it.
    ///
    /// Args:
    /// - `file`: File that declares the class.
    /// - `class`: File-local name of the class.
    /// - `field`: Bare name of a field with an entry in that file's `types`.
    ///
    /// Returns:
    /// True when every recorded type, declared or assigned, is null or a plain value
    /// (`is_plain_value`), and at least one is not null.
    fn field_is_plain_value(&self, file: &File, class: &str, field: &str) -> bool {
        let types = self.types(file, class, field);
        let null = |ty: &String| matches!(ty.as_str(), "None" | "NoneType" | "null" | "undefined");
        types.iter().any(|ty| !null(ty))
            && types
                .iter()
                .all(|ty| null(ty) || self.is_plain_value(file, ty))
    }

    /// Check that no value of a type is a function.
    ///
    /// | Language | Plain values |
    /// |---|---|
    /// | Python | built-in types with their containers, and instances of project classes whose bases are all known and no protocol (`python_instance`) |
    /// | TypeScript, JavaScript | `string`, `number`, `boolean`, `bigint` |
    /// | Rust | numbers, `bool`, `char`, `str`, `String` |
    /// | Kotlin, Java, C# | the library types nothing can derive from (`Scoping::is_final`) |
    ///
    /// A container is a plain value even if functions are inside it: reading the field
    /// gives the container.
    ///
    /// Args:
    /// - `file`: File that declares the type, which gives the language.
    /// - `ty`: One resolved type, as `types` returns it.
    ///
    /// Returns:
    /// True for the types of the table. False for every other type.
    fn is_plain_value(&self, file: &File, ty: &str) -> bool {
        match file.language {
            Language::Python => self.python_instance(ty),
            Language::TypeScript | Language::JavaScript => {
                matches!(ty, "string" | "number" | "boolean" | "bigint")
            }
            Language::Rust => matches!(
                ty,
                "u8" | "u16"
                    | "u32"
                    | "u64"
                    | "u128"
                    | "usize"
                    | "i8"
                    | "i16"
                    | "i32"
                    | "i64"
                    | "i128"
                    | "isize"
                    | "f32"
                    | "f64"
                    | "bool"
                    | "char"
                    | "str"
                    | "String"
            ),
            Language::Kotlin | Language::Java | Language::CSharp => {
                types::scoping::is_final(file, ty)
            }
            Language::CFamily | Language::Config | Language::Other => false,
        }
    }

    /// Determine what a cooperative `super` call can select. A subclass may
    /// insert another implementation between the lexical class and its base.
    ///
    /// Args:
    /// - `class`: Class containing the call.
    /// - `target`: Qualified method being investigated.
    ///
    /// Returns:
    /// Answer and reason. A match possible only in some instance orders stays unknown.
    fn super_dispatch(&self, class: &str, target: &str) -> (&'static str, String) {
        let select = |receiver: &str| {
            let order = self.linearizations.get(receiver)?;
            let start = order.iter().position(|c| c == class)?;
            order[start + 1..]
                .iter()
                .find_map(|base| self.own_corresponding(base, target))
        };
        if select(class)
            .as_deref()
            .is_some_and(|id| matches_target(id, target))
        {
            return ("reaches", "next declaration in lookup order".into());
        }
        if self.providers.get(class).is_none_or(|providers| {
            providers
                .iter()
                .any(|c| select(c).is_none_or(|id| matches_target(&id, target)))
        }) {
            return ("unknown", "cooperative super".into());
        }
        (
            "ruled_out",
            "another declaration follows the class in every known lookup order".into(),
        )
    }

    /// Decide whether a called Python value, by its declared type, cannot be one of some
    /// classes.
    ///
    /// A class is itself a callable that returns its instance. So a value declared
    /// `Callable[P, R]` can hold class `C` only if an instance of `C` is an `R`. That is
    /// decided per arm of `R`, for a class `C` whose ancestors are all known
    /// (`nominal_python_class`):
    ///
    /// | Arm of `R` | An instance of `C` is one |
    /// |---|---|
    /// | `None` or a built-in type | never |
    /// | a class whose ancestors are all known | exactly when the arm is `C` or an ancestor of `C` |
    /// | anything else | not known |
    ///
    /// The table needs every class that runs the constructor and every ancestor of each.
    /// A wildcard import can bind any name of its file, the name of a base included, so a
    /// class of that file may be below a class Codalu doesn't see it under. With one
    /// such import anywhere in the project's Python files nothing is ruled out here.
    ///
    /// Args:
    /// - `types`: Resolved candidate types of the called expression.
    /// - `classes`: Classes whose construction would run the queried constructor.
    ///
    /// Returns:
    /// True only when there is at least one candidate type, every one is a library
    /// `Callable` with a kept return type (`types::kept_callable_return`), every class is
    /// a `nominal_python_class`, by the table no instance of any of the classes is any
    /// arm, and no Python file of the project has a wildcard import. A class with a
    /// metaclass, a decorator, a `__new__`, a second definition or an unknown base is
    /// never ruled out this way, and neither is a call through a value that may return a
    /// protocol or a class with such an ancestor.
    pub(super) fn callable_cannot_construct(&self, types: &[String], classes: &Set<&str>) -> bool {
        if types.is_empty() || !classes.iter().all(|class| self.nominal_python_class(class)) {
            return false;
        }
        types.iter().all(|ty| {
            types::kept_callable_return(ty).is_some_and(|arms| {
                arms.iter().all(|arm| {
                    types::is_none_or_builtin(arm)
                        || (self.nominal_python_class(arm)
                            && classes
                                .iter()
                                .all(|class| !self.linearizations[*class].iter().any(|c| c == arm)))
                })
            })
        }) && !self.files.iter().any(|(path, file)| {
            !path.starts_with("@deps/")
                && file.language.is_python()
                && file.facts.imports.contains_key("*")
        })
    }

    /// Check that a Python class is created the plain way and has only known ancestors.
    ///
    /// For such a class, calling it gives an instance of it, and that instance is an
    /// instance of exactly the classes in its linearization. A metaclass, a decorator or
    /// a `__new__` of its own can make the call return something else. A protocol admits
    /// values by their shape. A base Codalu hasn't read could be a `str`, or could
    /// register other classes as its own.
    ///
    /// The linearization itself has to be the one the program runs with. It is not known
    /// to be when the class's name has a second definition, as in the two branches of an
    /// `if`: the class statement that names it as a base gets whichever one ran. A
    /// wildcard import in the class's file makes it uncertain too; the caller checks that
    /// for the whole project (`callable_cannot_construct`).
    ///
    /// Args:
    /// - `class`: Qualified class name.
    ///
    /// Returns:
    /// True when `class` has a linearization in which every entry is `object`, one of
    /// Python's built-in exception classes (`python_exception`), or a Python class Codalu
    /// has read that is a `plain_python_class`.
    pub(super) fn nominal_python_class(&self, class: &str) -> bool {
        self.linearizations.get(class).is_some_and(|order| {
            order.iter().all(|c| {
                matches!(c.as_str(), "object" | "builtins.object")
                    || python_exception(c)
                    || self.plain_python_class(c)
            })
        })
    }

    /// Check one Python class Codalu has read for everything that makes its instances or
    /// its bases uncertain, without looking at its ancestors.
    ///
    /// Args:
    /// - `class`: Qualified class name.
    ///
    /// Returns:
    /// True when `class` is a class of a Python file that:
    /// - is no protocol and has no decorator and no metaclass;
    /// - has no `__new__` of its own, neither defined nor assigned in its body;
    /// - is the only definition of its name: its id has no `#N` suffix, on the class or on
    ///   a unit around it, and no `#2` variant of it exists.
    fn plain_python_class(&self, class: &str) -> bool {
        let Some((path, index)) = self.defs.get(class) else {
            return false;
        };
        let facts = &self.files[path].facts;
        let Some(unit) = facts.units.get(*index) else {
            return false;
        };
        let new = format!("{}.__new__", unit.name);
        path.ends_with(".py")
            && self.bases.contains_key(class)
            && !self.protocols.contains(class)
            && unit.decorators.is_empty()
            && calls::class_metaclass(unit).is_none()
            && !class.contains('#')
            && !self.defs.contains_key(&format!("{class}#2"))
            && !self.defs.contains_key(&format!("{class}.__new__"))
            && !facts.types.contains_key(&new)
            && !facts.value_aliases.contains_key(&new)
    }

    /// Check that a Python annotation describes an ordinary instance.
    /// A protocol can admit a free function by its shape. An unknown base
    /// might also supply a callable or an open-ended interface.
    ///
    /// Args:
    /// - `ty`: One resolved candidate for a local value.
    ///
    /// Returns:
    /// True for a simple built-in value or a concrete Python hierarchy
    /// with no unresolved base or structural contract.
    pub(super) fn python_instance(&self, ty: &str) -> bool {
        matches!(ty, "None" | "NoneType")
            || python_builtin(ty)
            || self.linearizations.get(ty).is_some_and(|order| {
                order.iter().all(|c| {
                    matches!(c.as_str(), "object" | "builtins.object")
                        || (!self.protocols.contains(c)
                            && self.bases.contains_key(c)
                            && self.defs[c].0.ends_with(".py"))
                })
            })
    }

    /// Decide whether a single candidate receiver type `k` can dispatch to `target`.
    ///
    /// Returns one of four answers paired with a human-readable explanation:
    /// - `"reaches"`: `k` resolves directly to `target`, reaches `target` without a covering
    ///   declaration, or (in Rust) selects a concrete implementation of trait method `target`.
    /// - `"covered"`: `k` resolves to a base/trait/protocol declaration `id` that `target`
    ///   has an obligation to honor; the explanation string is that declaration `id`.
    /// - `"ruled_out"`: `k` is null, an unrelated concrete/built-in type, an unrelated Rust
    ///   trait, a protocol that `target`'s class is excluded from, or a protocol with a
    ///   required member that the class does not match.
    /// - `"unknown"`: lookup budget ran out, `k` has no resolvable member and cannot be
    ///   excluded, `target` is a numbered conditional duplicate (`#N`), `target` could be
    ///   reached without an obligation, `target`'s class is dynamic against a protocol, or
    ///   `k` is a protocol whose members are all optional and the class is not excluded from it.
    ///
    /// Args:
    /// - `k`: Candidate receiver type, including `"?"` and `"?budget"` markers.
    /// - `target`: Qualified member ID being investigated.
    ///
    /// Returns:
    /// `(answer, reason)` where `reason` is the declaration ID when `answer == "covered"`.
    fn dispatch(&self, k: &str, target: &str) -> (&'static str, String) {
        self.dispatch_member(k, target, last(target))
    }

    /// Resolve member dispatch using a specific called member name `site_member` (allowing
    /// class member aliases such as `Canvas.draw = _draw` to match `d.draw()` against protocols
    /// and unrelated classes).
    ///
    /// Args:
    /// - `k`: Candidate receiver type, including `"?"` and `"?budget"` markers.
    /// - `target`: Qualified member or aliased function ID being investigated.
    /// - `site_member`: Member identifier written at the call/access site.
    ///
    /// Returns:
    /// `(answer, reason)` where `reason` is the declaration ID when `answer == "covered"`.
    fn dispatch_member(&self, k: &str, target: &str, site_member: &str) -> (&'static str, String) {
        if let Some(arms) = types::unwrap_type_of(self, k) {
            let mut best = ("ruled_out", "empty type[] receiver".into());
            let mut first = true;
            for arm in arms {
                let ans = self.dispatch_member(arm, target, site_member);
                if first || rank(ans.0) > rank(best.0) {
                    best = ans;
                    first = false;
                }
            }
            return best;
        }
        if matches!(k, "None" | "null" | "undefined" | "NoneType") {
            return ("ruled_out", "null receiver".into());
        }
        let class = self.declaring_type(target);
        let m = site_member;
        // Python built-ins (e.g. `dict`, `str`) can be subclassed in project code, so
        // only rule out a built-in receiver when every known provider of `class.m` is a
        // concrete non-builtin Python class with no built-in ancestor.
        if python_builtin(k)
            && self.providers.get(class).is_some_and(|types| {
                !types.is_empty()
                    && types.iter().all(|ty| {
                        self.python_instance(ty)
                            && !python_builtin(ty)
                            && self.ancestors(ty).iter().all(|base| !python_builtin(base))
                    })
            })
        {
            return (
                "ruled_out",
                format!("no provider of {class}.{m} inherits from {}", bare(k)),
            );
        }
        if k == types::BUDGET {
            return ("unknown", "receiver lookup budget exhausted".into());
        }
        let lookup_member = |owner: &str| {
            if m == last(target) {
                self.corresponding(owner, target)
            } else {
                self.member(owner, m)
            }
        };
        let id = lookup_member(k);
        if id.as_deref() == Some(target) {
            return (
                "reaches",
                if m == last(target) {
                    target.into()
                } else {
                    format!("member alias of {target}")
                },
            );
        }
        let target_trait = self.impl_contracts.get(target);
        let is_rust_trait = self.defs.get(k).is_some_and(|(p, i)| {
            let u = &self.files[p].facts.units[*i];
            self.files[p].language.is_rust()
                && (u.is_trait || self.impl_contracts.values().any(|tr| tr == k))
        });
        let possible = self.providers.get(k).is_some_and(|providers| {
            providers.iter().any(|n| {
                if is_rust_trait {
                    if let Some(impl_id) =
                        self.trait_impl_methods
                            .get(&(n.clone(), k.to_owned(), m.to_owned()))
                    {
                        return matches_target(impl_id, target);
                    }
                    for anc in self.ancestors(k).iter().skip(1) {
                        if let Some(impl_id) =
                            self.trait_impl_methods
                                .get(&(n.clone(), anc.clone(), m.to_owned()))
                        {
                            return matches_target(impl_id, target);
                        }
                    }
                    return (n == class || self.ancestors(n).iter().any(|a| a == class))
                        && target_trait.is_some_and(|tr| {
                            tr == k || self.ancestors(k).iter().any(|a| a == tr)
                        });
                }
                lookup_member(n).is_some_and(|c| matches_target(&c, target))
                    || target_trait.is_some_and(|tr| {
                        self.trait_impl_methods
                            .get(&(n.clone(), tr.clone(), m.to_owned()))
                            .is_some_and(|c| matches_target(c, target))
                    })
            })
        }) || ((target_trait.is_some() || m != last(target))
            && !self.bases.contains_key(class)
            && id
                .as_ref()
                .is_some_and(|d| self.obligations.contains_key(&(target.into(), d.clone()))));
        let Some(id) = id else {
            if possible && self.bases.contains_key(k) {
                return ("reaches", format!("{class} supplies {m}"));
            }
            let target_static = self.unit(target).is_some_and(|u| u.is_static);
            if target_static
                && let Some(inst) = self.member(k, m)
                && self.unit(&inst).is_some_and(|u| !u.is_static)
            {
                return (
                    "ruled_out",
                    format!("instance member {inst} cannot invoke static {target}"),
                );
            }
            if self.lacks(k, m, target_static) {
                return ("ruled_out", format!("no {m} on {k} or its providers"));
            }
            return ("unknown", format!("unresolved member on {k}"));
        };
        // In Rust, two unrelated traits can define methods with the same name. A call on
        // an unrelated trait/type `k` cannot dispatch to `impl target_trait for class`.
        if let Some(target_trait) = target_trait
            && k != class
            && self.bases.contains_key(k)
            && !self.ancestors(k).iter().any(|a| a == target_trait)
            && !self.ancestors(target_trait).iter().any(|a| a == k)
        {
            return (
                "ruled_out",
                format!("{target} implements {target_trait}, not {k}"),
            );
        }
        if target
            .strip_prefix(&id)
            .is_some_and(|suffix| suffix.starts_with('#'))
        {
            return ("unknown", format!("multiple definitions of {id}"));
        }
        if self
            .defs
            .get(target)
            .is_some_and(|(path, _)| self.files[path].language.is_rust())
            && self.obligations.contains_key(&(id.clone(), target.into()))
        {
            // In Rust, a concrete receiver can invoke a trait method by name. When the
            // queried target is the trait method itself, that call depends on the trait's
            // contract even though static lookup lands on the concrete impl `id`.
            return ("reaches", format!("{id} implements {target}"));
        }
        if possible && self.obligations.contains_key(&(target.into(), id.clone())) {
            return ("covered", id);
        }
        if possible {
            return ("unknown", format!("possible provider of {id}"));
        }
        if self.protocols.contains(k) {
            if self
                .excluded_pairs
                .contains(&(class.to_owned(), k.to_owned()))
            {
                return ("ruled_out", format!("excluded protocol {k}"));
            }
            // Any protocol whose declared members are all optional (`onClose?()`) cannot be
            // ruled out merely by absence of an explicit binding if `class` wasn't excluded.
            if self
                .protocol_roles
                .get(k)
                .is_some_and(|roles| roles.values().all(|role| role.optional))
            {
                return (
                    "unknown",
                    format!("{class} may match optional protocol {k}"),
                );
            }
            // A class, any ancestor, or any concrete subclass with `__getattr__` or an index
            // signature might satisfy a protocol dynamically even without static members.
            let is_dynamic = |c: &str| {
                self.defs.get(c).is_some_and(|(path, i)| {
                    let f = &self.files[path].facts;
                    f.dynamic.contains(&f.units[*i].name)
                })
            };
            let dynamic = self.ancestors(class).iter().any(|a| is_dynamic(a))
                || self
                    .providers
                    .get(class)
                    .is_some_and(|ps| ps.iter().any(|p| is_dynamic(p)));
            if dynamic {
                return ("unknown", format!("dynamic class {class} may satisfy {k}"));
            }
            return ("ruled_out", format!("{class} does not match protocol {k}"));
        }
        ("ruled_out", format!("different member {id}"))
    }
    /// Identify files that can possibly produce or hold an expression typed as one of
    /// `target_types` (including through properties, return annotations, class fields,
    /// module globals, type aliases, `TypeVar` bounds, or transitive chains). Iterates to
    /// a fixed point so multi-hop aliases, factories, and globals never depend on file order.
    /// The iteration ends after 32 rounds at the latest, so a longer chain can be missed.
    ///
    /// Args:
    /// - `target_types`: Qualified class or protocol IDs of interest for this query.
    /// - `extra_tokens`: Additional initial tokens (such as `"Module"` or PyO3 class names).
    /// - `include_unannotated_factories`: Include functions without a return annotation that
    ///   contain a site (a call, read or reference) whose expression mentions one of the tokens,
    ///   and module globals and class fields of unknown type whose initializer mentions one. The
    ///   initializer of an annotated one isn't recorded, so a token used anywhere in its file counts.
    ///
    /// Returns:
    /// Boolean mask aligned with `self.paths`; true means the file must be scanned.
    fn relevant_files_for_types(
        &self,
        target_types: &Set<&str>,
        extra_tokens: &Set<&str>,
        include_unannotated_factories: bool,
    ) -> Vec<bool> {
        if target_types.is_empty() && extra_tokens.is_empty() {
            return vec![false; self.paths.len()];
        }
        let mut tokens: Set<String> = Set::new();
        for &ty in target_types {
            tokens.insert(last(ty).to_owned());
            if let Some(aliases) = self.spellings.get(ty) {
                tokens.extend(aliases.iter().cloned());
            }
        }
        for &tok in extra_tokens {
            tokens.insert(tok.to_owned());
            if let Some(aliases) = self.spellings.get(tok) {
                tokens.extend(aliases.iter().cloned());
            }
        }
        // Check whether a resolved type string mentions one of `target_types`
        // (either directly or inside a container/union such as `list[Console]`).
        let hits_target = |resolved: &str| {
            let b = bare(resolved);
            target_types.contains(b)
                || target_types.iter().any(|&ty| resolved.contains(ty))
                || extra_tokens.contains(last(b))
        };
        let add_unit_tokens = |tokens: &mut Set<String>, file: &File, unit_name: &str| -> bool {
            let mut changed = false;
            let name = last(unit_name);
            if !name.is_empty() {
                changed |= tokens.insert(name.to_owned());
                let id = join(&file.module, unit_name);
                if let Some(aliases) = self.spellings.get(&id) {
                    for a in aliases {
                        changed |= tokens.insert(a.clone());
                    }
                }
            }
            changed
        };
        // Both steps run in one loop to a joint fixed point, because a factory can return a
        // global and a global can hold what a factory returned.
        for _ in 0..32 {
            let mut changed = false;
            // Functions/properties returning a target type (or `Self` on a target type), plus
            // type aliases and type bounds resolving to a target type.
            for file in self.files.values() {
                for (unit_idx, u) in file.facts.units.iter().enumerate() {
                    let mentions_any = transfers::mentions(&u.returns, &tokens)
                        || u.overloads
                            .iter()
                            .any(|o| transfers::mentions(&o.returns, &tokens));
                    if mentions_any {
                        let resolved_match = self
                            .declared(file, &u.name, &u.returns)
                            .iter()
                            .any(|t| hits_target(t))
                            || u.overloads.iter().any(|o| {
                                self.declared(file, &o.name, &o.returns)
                                    .iter()
                                    .any(|t| hits_target(t))
                            });
                        let self_match = (u.returns.contains("Self")
                            || u.overloads.iter().any(|o| o.returns.contains("Self")))
                            && target_types
                                .contains(self.declaring_type(&join(&file.module, &u.name)));
                        if resolved_match || self_match {
                            changed |= add_unit_tokens(&mut tokens, file, &u.name);
                        }
                    } else if include_unannotated_factories
                        && u.returns.is_empty()
                        && u.overloads.is_empty()
                        && u.kind == "function"
                        && file
                            .facts
                            .sites
                            .iter()
                            .any(|s| s.owner == unit_idx && transfers::mentions(&s.expr, &tokens))
                    {
                        changed |= add_unit_tokens(&mut tokens, file, &u.name);
                    }
                }
                for (alias, rhs) in file
                    .facts
                    .type_aliases
                    .iter()
                    .chain(&file.facts.type_bounds)
                {
                    if transfers::mentions(rhs, &tokens)
                        && self
                            .declared(file, parent(alias), rhs)
                            .iter()
                            .any(|t| hits_target(t))
                    {
                        changed |= add_unit_tokens(&mut tokens, file, alias);
                    }
                }
            }
            // Module globals, class fields, and aliased globals reaching targets.
            for file in self.files.values() {
                // An annotation such as `X: Any = get()` is recorded without its initializer, so
                // the names used anywhere in the file have to stand for it.
                let initializer_unseen = include_unannotated_factories
                    && tokens
                        .iter()
                        .any(|t| file.facts.uses.contains_key(t.as_str()));
                for (k, vals) in &file.facts.types {
                    let cross_file =
                        !k.contains('.') || self.bases.contains_key(&join(&file.module, parent(k)));
                    let may_mention = vals.iter().any(|v| {
                        transfers::mentions(v, &tokens) || initializer_unseen && !v.starts_with('=')
                    });
                    if cross_file && may_mention {
                        let scope = parent(k);
                        let var = last(k);
                        // The type of an initializer such as `get().eval()` or `[get()]` stays
                        // open if `get` is an unannotated factory. It may hold a target.
                        let hits = self.types(file, scope, var).iter().any(|t| {
                            hits_target(t)
                                || include_unannotated_factories && types::contains_top_type(t)
                        }) || vals.iter().any(|v| {
                            v.strip_prefix('=')
                                .is_some_and(|rhs| tokens.contains(last(rhs)))
                        });
                        if hits {
                            changed |= add_unit_tokens(&mut tokens, file, k);
                        }
                    }
                }
            }
            if !changed {
                break;
            }
        }
        self.paths
            .iter()
            .map(|path| {
                let f = &self.files[path];
                f.review
                    && (f.facts.imports.contains_key("*")
                        || tokens.iter().any(|t| f.facts.uses.contains_key(t.as_str()))
                        || f.facts
                            .types
                            .values()
                            .flatten()
                            .any(|v| transfers::mentions(v, &tokens))
                        || f.facts
                            .imports
                            .values()
                            .any(|v| transfers::mentions(v, &tokens)))
            })
            .collect()
    }
}

/// Precomputed query plan shared across per-file parallel evaluation in [`View::impact`].
pub(super) struct ImpactPlan<'a> {
    /// Exact qualified target ID being queried.
    pub(super) target: &'a str,
    /// Unit metadata from `self` (or `other` when the target was removed in `self`).
    pub(super) unit: &'a Unit,
    /// Language of the file that declares it.
    pub(super) language: Language,
    /// True when `target` exists in `self` (false when present only in the comparison view).
    pub(super) present: bool,
    /// Bare member or symbol name (`last(target)`).
    pub(super) member: &'a str,
    /// Declaring type of `target` (in `self` if present, otherwise `other`).
    class: &'a str,
    /// True when `target` is a method/member of a class, interface, or Rust trait impl, or a
    /// function that a class has as a member through an alias (`draw = _draw`) or that has an
    /// obligation to a declaration.
    member_target: bool,
    /// True when `target` is a constructor (`__init__`, `__new__`, or `constructor`), or a
    /// native constructor exported to Python (PyO3 `#[new]`) under any Rust name.
    ctor: bool,
    /// True when `target` is a member `__call__` operation on a class, or a native member
    /// exported to Python as `__call__`.
    is_call_op: bool,
    /// True when concrete selections of classes implementing `target` should be emitted.
    select: bool,
    /// Identifier spellings (including aliases, hooks, and idioms) to pull from `Facts::uses`.
    names: Set<&'a str>,
    /// Concrete classes whose construction or selection can reach `target`.
    classes: Set<&'a str>,
    /// Python functions/classes decorated by a callable class implementing `target.__call__`.
    decorated_callables: Set<&'a str>,
    /// Python classes whose `metaclass=...` implements `target.__call__`.
    metaclass_targets: Set<&'a str>,
    /// Dataclass IDs whose generated constructor invokes `target` (as `__post_init__`).
    hooks: Set<&'a str>,
    /// True when `target` is `forward` on a `torch.nn.Module` subclass (invoked via `model(x)`).
    module_call: bool,
    /// True when `target` is a module-level Python `__getattr__` function.
    module_getattr: bool,
    /// True when `target` is `run` on a `threading.Thread` subclass (invoked via `t.start()`).
    thread_start: bool,
    /// `contextlib.closing` or `contextlib.aclosing` when `target` is `close` or `aclose`.
    closing: Option<&'static str>,
    /// True when `target` can be invoked via `obj(...)` (`__call__` or `torch.nn.Module.forward`).
    callable: bool,
    /// True when `target` is an implicit Python hook (`__call__`, `forward`, attribute hooks).
    implicit: bool,
    /// Callback table IDs that register `target` in a literal initializer.
    tables: Set<&'a str>,
    /// Exported Python names and aliases when `target` is a native extension export (e.g. PyO3).
    python: python_exports::PythonNames,
    /// Source file paths defining `target` in either view (for config `SourcePath` / `Include` hits).
    sources: Set<&'a str>,
    /// Path and file-local name of the function that `target`, a local function, never leaves
    /// ([`View::confining_function`]).
    confined: Option<(&'a str, &'a str)>,
    /// Per-file relevance mask (aligned with `View::paths`) for typed selector/operation scans.
    file_relevant: Vec<bool>,
}

/// Check whether a site is written inside a function, scopes nested in it included.
///
/// Args:
/// - `file`: File of the site.
/// - `site`: The site.
/// - `around`: File-local name of the function.
///
/// Returns:
/// True if the site's lexical scope or its owning unit is the function or lies in it.
fn site_is_inside(file: &File, site: &Site, around: &str) -> bool {
    let within = |name: &str| {
        name.strip_prefix(around)
            .is_some_and(|rest| rest.is_empty() || rest.starts_with('.'))
    };
    within(file.facts.scope_name(site.scope)) || within(&file.facts.units[site.owner].name)
}

/// Check whether a called function can read the caller's local variables by their names.
///
/// Args:
/// - `callee`: Resolved destination of the call, e.g. `builtins.locals`.
///
/// Returns:
/// True for `locals`, `vars`, `eval` and `exec` of Python, `eval` of JavaScript, and the
/// functions of `sys` and `inspect` that return stack frames.
fn reads_locals(callee: &str) -> bool {
    matches!(
        callee.strip_prefix("builtins.").unwrap_or(callee),
        "locals"
            | "vars"
            | "eval"
            | "exec"
            | "sys._getframe"
            | "sys._current_frames"
            | "inspect.currentframe"
            | "inspect.stack"
            | "inspect.trace"
            | "inspect.getouterframes"
            | "inspect.getinnerframes"
    )
}

/// Resolved metadata for a single candidate site inside [`View::classify_member_site`].
struct SiteContext<'a> {
    /// Checkout-relative path of the file containing `site`.
    path: &'a str,
    /// Linked file at `path`.
    file: &'a File,
    /// File-local lexical scope name at `site`.
    scope: &'a str,
    /// Candidate site under classification.
    site: &'a Site,
    /// Direct resolution of `site.expr` without receiver inference.
    direct: &'a str,
    /// Receiver prefix before the final `.` in `site.expr`, if any.
    recv: Option<&'a str>,
    /// True when `site` calls `contextlib.closing` / `aclosing` matching `plan.closing`.
    closes_argument: bool,
}

impl View {
    /// Precompute names, implementing classes, decorators, hooks, tables and
    /// relevant files for one [`View::impact`] query.
    ///
    /// Args:
    /// - `target`: Exact target ID present in at least one view.
    /// - `selectors`: Include concrete selections even when a declaration is documented.
    /// - `other`: Comparison view, or this view again for a single-version query.
    ///
    /// Returns:
    /// Query plan, or `None` when the target is absent from both views or handled by a convention.
    fn plan_impact<'a>(
        &'a self,
        target: &'a str,
        selectors: bool,
        other: &'a Self,
    ) -> Option<ImpactPlan<'a>> {
        let present = self.unit(target);
        let unit = present.or_else(|| other.unit(target))?;
        let target_view = if present.is_some() { self } else { other };
        if target_view.unit_convention(target).is_some() {
            return None;
        }
        let m = last(target);
        let class = target_view.declaring_type(target);
        let has_member_alias = unit.kind == "function"
            && (self.obligations.keys().any(|(i, _)| i == target)
                || self
                    .aliases
                    .keys()
                    .any(|a| self.bases.contains_key(parent(a)) && self.expand(a) == target));
        let member_target = self.bases.contains_key(class)
            || self.impl_contracts.contains_key(target)
            || has_member_alias
            || present.is_none()
                && (other.bases.contains_key(class) || other.impl_contracts.contains_key(target));
        let pyo3_export = self
            .python_export(target)
            .or_else(|| other.python_export(target));
        let pyo3_ctor = pyo3_export
            .as_ref()
            .is_some_and(|e| e.operation == crate::PythonOperation::Constructor);
        let pyo3_callable = pyo3_export.as_ref().is_some_and(|e| {
            e.operation == crate::PythonOperation::Callable && e.name == "__call__"
        });
        let ctor = matches!(m, "__init__" | "__new__" | "constructor") || pyo3_ctor;
        let is_call_op = (m == "__call__" || pyo3_callable) && member_target;
        let select = is_call_op
            || (unit.kind != "class"
                && self.obligations.keys().any(|(i, d)| {
                    i == target && (selectors || self.unit(d).is_some_and(|u| u.doc.is_empty()))
                }));
        let mut names = Set::from([m]);
        names.extend(unit.declared.property.as_deref());
        if ctor && target_view.is_scoped(target) {
            // `constructor() : this(1)` names neither the class nor the constructor.
            names.insert("this");
        }
        if unit.kind == "class" && target_view.is_scoped(target) {
            // `super(1)` builds the base class without naming it.
            names.insert("super");
        }
        if (ctor || unit.kind == "class")
            && target_view
                .defs
                .get(target)
                .is_some_and(|(path, _)| target_view.files[path].language == Language::CSharp)
        {
            // `Store store = new(1)` doesn't name the class either.
            names.insert("new");
        }
        let mut classes = Set::new();
        let mut decorated_callables = Set::new();
        let mut metaclass_targets = Set::new();
        if ctor || select {
            let hierarchy = if present.is_some() { self } else { other };
            for c in hierarchy.bases.keys() {
                if hierarchy
                    .corresponding(c, target)
                    .is_some_and(|id| matches_target(&id, target))
                    || pyo3_ctor && c == class
                {
                    names.insert(last(c));
                    classes.insert(c.as_str());
                }
            }
            if pyo3_ctor {
                classes.insert(class);
            }
        }
        if is_call_op {
            // A callable class used as a decorator (`@Cached def f()`) or metaclass
            // (`class C(metaclass=Meta)`) invokes `__call__` whenever `f(...)` or `C()` runs.
            let mut explicit_other_meta = Set::new();
            for (id, (p, idx)) in self.defs.iter() {
                let f = &self.files[p];
                if !f.language.is_python() {
                    continue;
                }
                let u = &f.facts.units[*idx];
                if u.decorators.iter().any(|dec| {
                    let resolved = self.resolve(f, parent(&u.name), dec);
                    classes.contains(resolved.as_str())
                        || self
                            .types(f, parent(&u.name), dec)
                            .iter()
                            .any(|t| classes.contains(t.as_str()))
                }) {
                    decorated_callables.insert(id.as_str());
                    names.insert(last(id));
                }
                if let Some(meta_raw) = calls::class_metaclass(u) {
                    let resolved = self.resolve(f, parent(&u.name), meta_raw);
                    if classes.contains(resolved.as_str()) {
                        metaclass_targets.insert(id.as_str());
                        names.insert(last(id));
                    } else {
                        explicit_other_meta.insert(id.as_str());
                    }
                }
            }
            // Subclasses inherit their base class's metaclass unless overridden.
            if !metaclass_targets.is_empty() {
                let direct_meta = metaclass_targets.clone();
                for c in self.bases.keys() {
                    if !explicit_other_meta.contains(c.as_str())
                        && self
                            .ancestors(c)
                            .iter()
                            .skip(1)
                            .any(|base| direct_meta.contains(base.as_str()))
                    {
                        metaclass_targets.insert(c.as_str());
                        names.insert(last(c));
                    }
                }
            }
        }
        let hooks: Set<_> = self
            .indirect
            .hooks
            .iter()
            .filter_map(|(id, hook)| (hook.target == target).then_some(id.as_str()))
            .collect();
        names.extend(hooks.iter().map(|id| last(id)));
        for dest in classes
            .iter()
            .chain(&hooks)
            .chain(&decorated_callables)
            .chain(&metaclass_targets)
            .copied()
            .chain([target])
        {
            if let Some(aliases) = other.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
            if let Some(aliases) = self.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
        }
        let module_call =
            m == "forward" && self.ancestors(class).iter().any(|b| self.torch_module(b));
        let module_getattr = m == "__getattr__"
            && unit.kind == "function"
            && self
                .unit(parent(target))
                .is_some_and(|u| u.kind == "module");
        let thread_start = m == "run"
            && self
                .ancestors(class)
                .iter()
                .any(|b| self.library_name(b) == Some("threading.Thread"));
        let closing = match m {
            "close" => Some("contextlib.closing"),
            "aclose" => Some("contextlib.aclosing"),
            _ => None,
        };
        match m {
            "forward" if module_call => {
                names.insert("__call__");
            }
            "run" if thread_start => {
                names.insert("start");
            }
            _ => {}
        }
        let callable = is_call_op || m == "__call__" || module_call;
        let implicit = module_call
            || is_call_op
            || matches!(
                m,
                "__call__" | "__getattr__" | "__getattribute__" | "__setattr__" | "__delattr__"
            );
        for (function, member, _) in &self.idioms {
            if member == m {
                names.insert(last(function));
                for (id, aliases) in self.spellings.iter() {
                    if id == function || unscoped(id) == function {
                        names.extend(aliases.iter().map(String::as_str));
                    }
                }
            }
        }
        if let Some(wrapper) = closing {
            names.insert(last(wrapper));
            for (id, aliases) in self.spellings.iter() {
                if unscoped(id) == wrapper {
                    names.extend(aliases.iter().map(String::as_str));
                }
            }
        }
        let tables: Set<_> = self
            .indirect
            .tables
            .iter()
            .filter_map(|(id, callbacks)| callbacks.contains(target).then_some(id.as_str()))
            .collect();
        let python = self.python_names(target, other);
        let sources: Set<_> = [self, other]
            .into_iter()
            .filter_map(|view| view.defs.get(target).map(|(path, _)| path.as_str()))
            .collect();
        let confined = target_view.confining_function(target);
        let file_relevant = if callable || select {
            let mut target_types: Set<&str> = classes.clone();
            if callable {
                target_types.insert(class);
                for (imp, decl) in self.obligations.keys() {
                    if imp == target {
                        target_types.insert(self.declaring_type(decl));
                    }
                }
                if module_call {
                    for c in self.bases.keys() {
                        let anc = self.ancestors(c);
                        if anc.iter().any(|b| self.torch_module(b)) {
                            target_types.insert(c.as_str());
                            for b in anc.iter() {
                                if self.torch_module(b) {
                                    // Leak-free lifetime: reference stored inside `self.bases`
                                    if let Some(found) = self
                                        .bases
                                        .get(c)
                                        .into_iter()
                                        .flatten()
                                        .find(|base| base.as_str() == b.as_str())
                                    {
                                        target_types.insert(found.as_str());
                                    }
                                }
                            }
                        }
                    }
                }
            }
            let mut extra_tokens: Set<&str> = Set::new();
            if module_call {
                extra_tokens.insert("Module");
            }
            if is_call_op {
                for py_cls in python.class_names() {
                    extra_tokens.insert(py_cls.as_str());
                }
            }
            self.relevant_files_for_types(&target_types, &extra_tokens, module_call)
        } else {
            vec![false; self.paths.len()]
        };
        let language = target_view.files[&target_view.defs[target].0].language;
        Some(ImpactPlan {
            target,
            unit,
            language,
            present: present.is_some(),
            member: m,
            class,
            member_target,
            ctor,
            is_call_op,
            select,
            names,
            classes,
            decorated_callables,
            metaclass_targets,
            hooks,
            module_call,
            module_getattr,
            thread_start,
            closing,
            callable,
            implicit,
            tables,
            python,
            sources,
            confined,
            file_relevant,
        })
    }

    /// Name the function that a local function never leaves (`confining_function`).
    ///
    /// Args:
    /// - `target`: Qualified ID of the function.
    ///
    /// Returns:
    /// Qualified ID of the function around it, or of the scope of an anonymous one. `None` when
    /// `target` may be reached from elsewhere or is absent.
    pub fn confined_to(&self, target: &str) -> Option<String> {
        let (path, around) = self.confining_function(target)?;
        Some(join(&self.files[path].module, around))
    }

    /// Name the function that a local function never leaves.
    ///
    /// A local function is visible in the function around it and nowhere else. Code elsewhere
    /// can only run it if its value gets out, and for that something inside has to use its name
    /// for more than a call: return it, store it, pass it on. So if every use of the name inside
    /// is a plain call, a `kept()` or `x.kept()` anywhere else is another `kept`.
    ///
    /// The function around it can be anonymous, such as the callback of a test. A block is no
    /// function: `if (x) { function kept() {} }` declares `kept` for the code after the block
    /// too, outside strict mode. So the uses in the whole function around the block count, and a
    /// function in a block at the top of a file is not local.
    ///
    /// Args:
    /// - `target`: Qualified ID of the function.
    ///
    /// Returns:
    /// Path and file-local name of the function around it, or of the scope of an anonymous one.
    /// `None` when the target is no function inside a function, or has a class between the two,
    /// and when its value may get out:
    /// - a use inside the enclosing function, nested scopes included, is no plain call;
    /// - it has a decorator, a second definition in its scope, or `Unit::leaves_scope`;
    /// - code inside looks locals up by name (`reads_locals`);
    /// - the file has a coverage gap, so a use may be missing.
    fn confining_function(&self, target: &str) -> Option<(&str, &str)> {
        let (path, index) = self.defs.get(target)?;
        let file = &self.files[path];
        let facts = &file.facts;
        let unit = facts.units.get(*index)?;
        let mut around = parent(&unit.name);
        while let Some(local) = facts.local_scopes.iter().find(|s| s.name == around)
            && local.kind == LocalKind::Block
        {
            around = parent(around);
        }
        let is_function = facts.local_scopes.iter().any(|s| s.name == around)
            || facts.units.iter().any(|u| {
                u.name == around
                    && matches!(u.kind, "function" | "method" | "get" | "set" | "delete")
            });
        if unit.kind != "function"
            || !is_function
            || unit.leaves_scope
            || !unit.decorators.is_empty()
            || !facts.gaps.is_empty()
            || unit.name.contains('#')
            || self.defs.contains_key(&format!("{target}#2"))
        {
            return None;
        }
        let name = last(&unit.name);
        facts
            .sites
            .iter()
            .filter(|s| site_is_inside(file, s, around))
            .all(|s| match s.expr.strip_prefix(name) {
                Some("") => s.kind == SiteKind::Call,
                // `kept().strip()` uses what the call returned, `kept.cache` the function.
                Some(rest) if rest.starts_with(['.', '[']) => false,
                _ => s.kind != SiteKind::Call || !reads_locals(&self.direct(path, file, s)),
            })
            .then_some((path.as_str(), around))
    }

    /// Collect and classify all candidate impact sites inside one file.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `index`: Index of the file in `self.paths`.
    ///
    /// Returns:
    /// Classified JSON site rows for this file in site order.
    fn impact_file(&self, plan: &ImpactPlan<'_>, index: usize) -> Vec<Value> {
        let path = &self.paths[index];
        let f = &self.files[path];
        if !f.review {
            return vec![];
        }
        let mut indexed = Map::new();
        let mut work = Set::new();
        if !plan.tables.is_empty() {
            for (j, raw) in &f.facts.indexed_calls {
                let scope = f.facts.scope_name(f.facts.sites[*j].scope);
                let table = self.resolve(f, scope, raw);
                if plan.tables.contains(table.as_str()) {
                    indexed.insert(*j, table);
                    work.insert(*j);
                }
            }
        }
        let mut search = |n: &str| {
            if let Some(entries) = f.facts.uses.get(n) {
                work.extend(entries.iter().map(|j| *j as usize));
            }
        };
        if unscoped(&f.module).starts_with("@config/") || f.language.is_rust() {
            for source in &plan.sources {
                search(source.rsplit('/').next().unwrap_or(source));
            }
        }
        if let Some(public) = plan.python.in_file(path) {
            public.for_each(search);
        } else {
            plan.names.iter().copied().for_each(&mut search);
        }
        let scan_typed = plan.file_relevant[index];
        let pkg_mod = parent(plan.target);
        let touches_pkg = plan.module_getattr
            && (f.module == pkg_mod
                || f.facts
                    .imports
                    .iter()
                    .flat_map(|(k, raw)| {
                        let scope = parent(k);
                        let primary = (!raw.is_empty()).then_some((scope, raw.as_str()));
                        let alts = f
                            .facts
                            .alternatives
                            .get(k)
                            .into_iter()
                            .flatten()
                            .map(move |a| (scope, a.as_str()));
                        primary.into_iter().chain(alts)
                    })
                    .any(|(scope, raw)| {
                        let rel = relative_in(f, path, scope, raw);
                        let expanded = self.expand(&rel);
                        [rel.as_str(), expanded.as_str()].into_iter().any(|cand| {
                            cand == pkg_mod
                                || cand
                                    .strip_prefix(pkg_mod)
                                    .is_some_and(|rest| rest.starts_with('.'))
                        })
                    }));
        if (plan.implicit && !plan.callable && !plan.module_getattr)
            || ((plan.callable || plan.select) && scan_typed)
            || plan.unit.kind == "module"
            || touches_pkg
            || plan.ctor && self.foreign_site(plan, f) != Some(false)
            || plan.unit.declared.runs_on_call
        {
            // A constructor also runs through a value or `super`, where nothing has its name. In
            // a language that can't use the class such a place would be a match without any reason.
            let is_py = f.language.is_python();
            let value_call = plan.callable && is_py && scan_typed;
            let attributes = plan.implicit && !plan.callable && !plan.module_getattr && is_py;
            let constructor = plan.ctor && (plan.member == "constructor" || is_py);
            let scan_select = plan.select && scan_typed;
            for (j, s) in f.facts.sites.iter().enumerate() {
                let site_scope = f.facts.scope_name(s.scope);
                let direct_pkg = touches_pkg
                    && (matches!(s.kind, SiteKind::Import | SiteKind::Alias)
                        || matches!(s.kind, SiteKind::Read | SiteKind::Call)
                            && (parent(&self.direct(path, f, s)) == pkg_mod
                                || s.expr.rsplit_once('.').is_some_and(|(r, _)| {
                                    self.resolve(f, site_scope, r) == pkg_mod
                                })
                                || matches!(
                                    self.direct(path, f, s).as_str(),
                                    "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
                                )));
                if s.kind == SiteKind::Call
                    && (attributes
                        || plan.unit.declared.runs_on_call && f.facts.scoping.is_some()
                        || value_call
                        || constructor
                            && (plan.member == "constructor" && s.expr == "super"
                                || (s.expr.starts_with("super(") && s.expr.ends_with(')'))
                                || f.facts.scoping.is_none()
                                    && self.value_binding(f, site_scope, &s.expr).is_some()
                                || is_py
                                    && s.expr.contains(['.', '[', '('])
                                    && !self.defs.contains_key(&self.direct(path, f, s))))
                    || attributes
                        && matches!(s.kind, SiteKind::Read | SiteKind::Write | SiteKind::Delete)
                    || scan_select
                        && matches!(s.kind, SiteKind::Reference | SiteKind::Read)
                        && (s.expr.contains('.') || self.binding(f, site_scope, &s.expr).is_some())
                    || plan.unit.kind == "module"
                        && matches!(s.kind, SiteKind::Import | SiteKind::Alias)
                    || direct_pkg
                {
                    work.insert(j);
                }
            }
        }
        let mut query_cache = types::QueryCache::default();
        let mut file_out = vec![];
        for j in work {
            let s = &f.facts.sites[j];
            if let Some(row) =
                self.classify_site(plan, path, f, s, indexed.get(&j), &mut query_cache)
            {
                file_out.push(row);
            }
        }
        file_out
    }

    /// Classify a member access or Operation `__call__` site by resolving its
    /// receiver evidence, dispatching across candidate types and checking guards.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `ctx`: Resolved metadata for the candidate site.
    /// - `query_cache`: Per-file type lookup cache.
    ///
    /// Returns:
    /// `(answer, reason, claims, origins)`, or `None` when the site doesn't apply.
    fn classify_member_site(
        &self,
        plan: &ImpactPlan<'_>,
        ctx: &SiteContext<'_>,
        query_cache: &mut types::QueryCache,
    ) -> Option<(&'static str, String, Vec<Value>, Vec<Value>)> {
        let m = plan.member;
        let s = ctx.site;
        let custom = self.idioms.iter().find(|(fun, member, _)| {
            member == m && (fun == ctx.direct || fun == unscoped(ctx.direct))
        });
        let mut operation_call = false;
        let operand = match (m, last(&s.expr), s.kind) {
            (_, _, SiteKind::Call) if custom.is_some() => match custom.unwrap().2 {
                Some(index) => s.args.get(index).map(|a| a.as_str()),
                None => ctx.recv,
            },
            (_, _, SiteKind::Call) if ctx.closes_argument => s.args.first().map(|a| a.as_str()),
            ("__getattribute__" | "__getattr__", _, SiteKind::Call)
                if matches!(
                    ctx.direct,
                    "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
                ) =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__setattr__", _, SiteKind::Call)
                if matches!(ctx.direct, "setattr" | "builtins.setattr") =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__delattr__", _, SiteKind::Call)
                if matches!(ctx.direct, "delattr" | "builtins.delattr") =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__getattr__" | "__getattribute__", _, SiteKind::Read | SiteKind::Call)
            | ("__setattr__", _, SiteKind::Write)
            | ("__delattr__", _, SiteKind::Delete) => ctx.recv,
            ("forward", "__call__", SiteKind::Call) if plan.module_call => ctx.recv,
            ("run", "start", SiteKind::Call) if plan.thread_start => ctx.recv,
            (_, n, _)
                if (n == m
                    && (self.bases.contains_key(plan.class)
                        || self.impl_contracts.contains_key(plan.target)))
                    || self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(n)) =>
            {
                ctx.recv
            }
            (_, _, SiteKind::Call)
                if (matches!(m, "__call__" | "forward") || plan.is_call_op)
                    && plan.callable
                    && !self.defs.contains_key(ctx.direct)
                    && ctx.path.ends_with(".py") =>
            {
                operation_call = true;
                Some(s.expr.as_str())
            }
            _ => return None,
        };
        let x = operand?;
        // Under the Operation rule, `__call__` (and PyTorch `model(x)`) only matches
        // calls whose callee resolves to a known type (target class, subclass, bound
        // named protocol, unstubbed `nn.Module`, PyO3 exported class, or unannotated `nn.Module`
        // receiver). Use the fast type cache to skip untyped anonymous `fn(...)` calls before
        // building full `Evidence`.
        let matches_pyo3_class = |ty: &str| {
            !plan.python.class_names().is_empty()
                && plan.python.class_names().contains(last(bare(ty)))
                && !self
                    .defs
                    .get(bare(ty))
                    .is_some_and(|(p, _)| p.ends_with(".py"))
        };
        if operation_call {
            let cached = self.types_cached(query_cache, ctx.file, ctx.scope, x);
            let root = x.split('.').next().unwrap_or(x);
            let relevant = cached.iter().any(|t| {
                if plan.module_call && self.torch_module(t) {
                    return true;
                }
                if plan.module_call
                    && (types::is_top_scalar(t) || matches!(t.as_str(), "None" | "NoneType"))
                    && (self.value_binding(ctx.file, ctx.scope, root).is_some()
                        || x.contains(['.', '[', '(']))
                {
                    return true;
                }
                if matches_pyo3_class(t) {
                    return true;
                }
                if !self.bases.contains_key(t) {
                    return false;
                }
                let ans = self.dispatch(t, plan.target).0;
                matches!(ans, "reaches" | "covered")
                    || (plan.module_call && self.ancestors(t).iter().any(|b| self.torch_module(b)))
            }) || (cached.iter().any(|t| t == "?")
                && self.decorated_return_hits_target(ctx.file, ctx.scope, x, plan.target, 0));
            if !relevant {
                return None;
            }
        }
        let evidence = self.evidence(ctx.file, ctx.scope, x);
        let mut types = evidence.types;
        let claims = evidence.claims;
        let origins = evidence.origins;
        // In Rust, intersection bounds (`dyn Draw + Send + Sync`, `<T: Draw + Serialize>`) emit
        // untracked external/auto traits alongside the local trait; when an indexed type/trait
        // in the intersection already covers or reaches `target`, ignore unindexed external
        // traits in the same intersection so they don't degrade `covered` to `unknown`.
        if ctx.file.language.is_rust() {
            let is_rust_marker = |t: &str| {
                !self.bases.contains_key(t)
                    && (matches!(
                        last(bare(t)),
                        "Send"
                            | "Sync"
                            | "Unpin"
                            | "Sized"
                            | "Copy"
                            | "Clone"
                            | "Debug"
                            | "PartialEq"
                            | "Eq"
                            | "PartialOrd"
                            | "Ord"
                            | "Hash"
                            | "Default"
                    ) || t.starts_with("std.marker.")
                        || t.starts_with("core.marker."))
            };
            let has_indexed_hit = types.iter().any(|t| {
                self.bases.contains_key(t)
                    && matches!(self.dispatch(t, plan.target).0, "reaches" | "covered")
            });
            if has_indexed_hit {
                types.retain(|t| {
                    t == "?"
                        || (self.bases.contains_key(t)
                            && !(self.unit(t).is_some_and(|u| u.is_trait)
                                && self.member(t, m).is_none()))
                });
            } else if types.iter().any(|t| t != "?" && !is_rust_marker(t)) {
                types.retain(|t| !is_rust_marker(t));
            }
        }
        let mut best = ("unknown", "no receiver information".into());
        // In Python, attributes and locals are often initialized to `None` and populated
        // later without a type annotation. If `None` is the *only* recorded binding, keep
        // the site `unknown` rather than letting `dispatch` rule it out as dead code.
        let null_only = ctx.file.language.is_python()
            && !types.is_empty()
            && types
                .iter()
                .all(|t| matches!(t.as_str(), "None" | "NoneType"));
        if null_only {
            best = ("unknown", "null-only receiver evidence".into());
        } else {
            let mut first = true;
            for t in types {
                let mut result = if operation_call && matches_pyo3_class(&t) {
                    (
                        "unknown",
                        format!("possible PyO3 export {} in Python", last(bare(&t))),
                    )
                } else if last(&s.expr) != m
                    && self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(last(&s.expr)))
                {
                    self.dispatch_member(&t, plan.target, last(&s.expr))
                } else {
                    self.dispatch(&t, plan.target)
                };
                if plan.module_call
                    && last(&s.expr) != "forward"
                    && !matches!(result.0, "ruled_out")
                    && self
                        .member(&t, "__call__")
                        .is_some_and(|d| !self.torch_module(parent(&d)))
                {
                    result = (
                        "unknown",
                        "override of Module.__call__ may bypass forward".into(),
                    );
                }
                if first || rank(result.0) > rank(best.0) {
                    best = result;
                }
                first = false;
            }
        }
        if best.0 == "covered"
            && let Some(guards) = ctx.file.facts.guards.get(&(s.owner, x.to_string()))
        {
            for guard in guards {
                let narrowed = self.resolve(ctx.file, ctx.scope, guard);
                if narrowed == plan.class
                    || self.member(&narrowed, m).as_deref() == Some(plan.target)
                {
                    best = ("reaches", "concrete type guard".into());
                    break;
                } else if !self.bases.contains_key(&narrowed) {
                    best = ("unknown", "unresolved type guard".into());
                }
            }
        }
        if let Some(super_cls) = self.super_target_class(ctx.file, ctx.scope, x) {
            best = self.super_dispatch(&super_cls, plan.target);
        }
        Some((best.0, best.1, claims, origins))
    }

    /// Check whether an expression `expr` (a direct call `make_op()`, a method call
    /// `factory.make_op()`, or a local binding `op = make_op()`) originates from a decorated
    /// callable whose declared return or overload annotations can dispatch to `target`.
    ///
    /// Used under the Operation rule when an unrecognized decorator degrades `infer` to `"?"`,
    /// ensuring `make_op()(x)`, `op = make_op(); op(x)`, and `factory.make_op()(x)` remain
    /// surfaced as `unknown` candidates without flooding unrelated anonymous calls.
    ///
    /// Args:
    /// - `f`: File containing `expr`.
    /// - `scope`: File-local lexical scope of `expr`.
    /// - `expr`: Callee expression being invoked as an Operation.
    /// - `target`: Qualified `__call__` / `forward` target ID.
    /// - `depth`: Bounded recursion depth for following local initializer bindings.
    ///
    /// Returns:
    /// `true` when `expr` traces to a decorated callable whose return/overload annotation
    /// can dispatch to `target`.
    fn decorated_return_hits_target(
        &self,
        f: &File,
        scope: &str,
        expr: &str,
        target: &str,
        depth: u8,
    ) -> bool {
        if depth > 4 {
            return false;
        }
        if let Some((callee_expr, _)) = types::suffix(expr, '(', ')') {
            let mut candidates = vec![self.resolve(f, scope, callee_expr)];
            if let Some((recv, m)) = callee_expr.rsplit_once('.') {
                for raw_rt in self.types(f, scope, recv) {
                    let rts: Vec<&str> = types::unwrap_type_of(self, &raw_rt)
                        .unwrap_or_else(|| vec![raw_rt.as_str()]);
                    for rt in rts {
                        if let Some(mid) = self.readable_member(rt, m) {
                            candidates.push(mid);
                        }
                    }
                }
            }
            return candidates.into_iter().any(|callee_id| {
                self.defs.get(&callee_id).is_some_and(|(cf, ci)| {
                    let cfile = &self.files[cf];
                    let cu = &cfile.facts.units[*ci];
                    if cu.decorators.is_empty() {
                        return false;
                    }
                    let returns = std::iter::once(cu.returns.as_str())
                        .chain(cu.overloads.iter().map(|o| o.returns.as_str()))
                        .filter(|r| !r.is_empty());
                    returns.into_iter().any(|ret| {
                        self.declared(cfile, &cu.name, ret)
                            .iter()
                            .any(|dt| matches!(self.dispatch(dt, target).0, "reaches" | "covered"))
                    })
                })
            });
        }
        if let Some((key, vals)) = self.binding(f, scope, expr) {
            return vals.iter().any(|v| {
                v.strip_prefix('=').is_some_and(|rhs| {
                    let (orig, inner) = rhs.split_once('\0').unwrap_or((parent(key), rhs));
                    self.decorated_return_hits_target(f, orig, inner, target, depth + 1)
                })
            });
        }
        false
    }

    /// Check whether a candidate Python call expression may construct a PyO3-exported class
    /// based on its inferred `type[...]` wrappers, class-object bindings, or initializer
    /// identifier tokens (avoiding raw substring matches such as `"Id"` inside `"get_node_id"`).
    ///
    /// Args:
    /// - `plan`: Precomputed query plan holding PyO3 exported class names and spellings.
    /// - `expr`: Written callee expression at the call site.
    /// - `types`: Inferred candidate types for `expr`.
    /// - `bindings`: Optional raw bindings from `Facts::types` when `expr` is a local variable.
    ///
    /// Returns:
    /// `true` when `expr` may construct one of `plan.python`'s exported classes.
    fn pyo3_ctor_match(
        &self,
        plan: &ImpactPlan<'_>,
        expr: &str,
        types: &[String],
        bindings: &[String],
    ) -> bool {
        if plan.python.class_names().is_empty() {
            return false;
        }
        types.iter().any(|t| {
            matches!(self.classify_type_wrapper(t, &plan.classes), (_, true))
                || types::unwrap_type_of(self, t).is_some_and(|arms| {
                    arms.into_iter()
                        .any(|arm| plan.python.class_names().contains(last(bare(arm))))
                })
                || ((last(expr) == "cls" || bindings.iter().any(|b| b.starts_with('=')))
                    && plan.python.class_names().contains(last(bare(t))))
        }) || bindings.iter().any(|b| {
            b.strip_prefix('=').is_some_and(|rhs| {
                plan.python
                    .spellings()
                    .any(|sp| contains_ident_token(rhs, sp))
            })
        })
    }

    /// Parse a `super` receiver expression (`super()`, `super`, or `super(Cls, self)`) into
    /// the qualified class whose subsequent MRO entries are searched.
    ///
    /// Args:
    /// - `f`: File containing the `super` call.
    /// - `scope`: Local lexical scope at the call site (possibly inside a comprehension).
    /// - `expr`: Written receiver or callee expression.
    ///
    /// Returns:
    /// Qualified class ID starting the `super` lookup. `None` when `expr` is not `super`, when
    /// no class encloses `scope` for the short forms, or when the class `Cls` is not indexed.
    fn super_target_class(&self, f: &File, scope: &str, expr: &str) -> Option<String> {
        if expr == "super()" || expr == "super" {
            let cls = self.enclosing_class(f, scope);
            return (!cls.is_empty()).then_some(cls);
        }
        let inner = expr.strip_prefix("super(")?.strip_suffix(')')?;
        let args = types::parts(inner, ',');
        let first = args.first().copied()?.trim();
        let cls = if first.is_empty() {
            self.enclosing_class(f, scope)
        } else {
            self.resolve(f, scope, first)
        };
        (!cls.is_empty() && self.bases.contains_key(&cls)).then_some(cls)
    }

    /// Check whether a Python module member resolved to `raw` already exists statically in
    /// `pkg_mod` (either as a unit, alias/re-export, module variable, type alias, or export)
    /// so PEP 562 module `__getattr__` won't run for that access.
    ///
    /// Args:
    /// - `pkg_mod`: Qualified module ID defining `__getattr__`.
    /// - `raw`: Resolved module-relative candidate (`pkg_mod.<attr>`).
    ///
    /// Returns:
    /// True if `pkg_mod` defines, aliases, or exports `last(raw)`.
    fn is_defined_in_module(&self, pkg_mod: &str, raw: &str) -> bool {
        if self.defs.contains_key(raw) || self.aliases.contains_key(raw) {
            return true;
        }
        let attr = last(raw);
        let Some((p, _)) = self.defs.get(pkg_mod) else {
            return false;
        };
        let pkg_facts = &self.files[p].facts;
        pkg_facts.types.contains_key(attr)
            || pkg_facts.type_aliases.contains_key(attr)
            || pkg_facts.type_bounds.contains_key(attr)
            || pkg_facts.exports.iter().any(|e| e == attr)
    }

    /// Check whether a resolved type string represents a class object wrapping one of
    /// `classes` (`type[C]`, `Type[C]`, `typing.Type[C]`, etc., including unions inside `type[...]`).
    ///
    /// Args:
    /// - `t`: Resolved candidate type string.
    /// - `classes`: Set of implementing classes for the queried constructor.
    ///
    /// Returns:
    /// `(exact, open)`: `exact` is true when an arm inside the wrapper is one of `classes`;
    /// `open` is true when an arm is or contains an unknown or top type (`type[Any]`), so the
    /// wrapper may hold any class. Both are false when `t` is no `type[...]` wrapper.
    fn classify_type_wrapper(&self, t: &str, classes: &Set<&str>) -> (bool, bool) {
        let Some((base, args)) = types::generic(t) else {
            return (false, false);
        };
        let lib = self.library_name(base).unwrap_or(base);
        if !matches!(
            lib,
            "type" | "builtins.type" | "typing.Type" | "typing_extensions.Type"
        ) {
            return (false, false);
        }
        let arms = types::parts(args, '|');
        let exact = arms.iter().any(|a| classes.contains(bare(a)));
        let is_any = arms.iter().any(|a| types::contains_top_type(a));
        (exact, is_any)
    }

    /// Resolve a config `SourcePath` or Rust `Include` literal against the file's directory.
    /// For a config file, also try each ancestor directory up to the checkout root, and then
    /// the source root of each file in `sources` (recorded, or derived from its module name).
    ///
    /// Args:
    /// - `path`: Path of the file containing the site.
    /// - `config`: True for `@config/` entries, false for code `include_str!` sites.
    /// - `expr`: Raw written path literal.
    /// - `sources`: Candidate defining file paths for the queried target.
    ///
    /// Returns:
    /// Matched checkout-relative file path inside `sources`, if any.
    fn resolve_source_path(
        &self,
        path: &str,
        config: bool,
        expr: &str,
        sources: &Set<&str>,
    ) -> Option<String> {
        use std::path::Path;
        let directory = Path::new(path).parent().unwrap_or(Path::new(""));
        if let Some(found) =
            indexed_path(&self.checkout, directory, expr).filter(|p| sources.contains(p.as_str()))
        {
            return Some(found);
        }
        if !config {
            return None;
        }
        // Walk ancestors from the config directory toward checkout root (covering project root
        // and parent source directories).
        let mut anc = directory;
        while let Some(parent_dir) = anc.parent() {
            if let Some(found) = indexed_path(&self.checkout, parent_dir, expr)
                .filter(|p| sources.contains(p.as_str()))
            {
                return Some(found);
            }
            anc = parent_dir;
        }
        if let Some(found) = indexed_path(&self.checkout, Path::new(""), expr)
            .filter(|p| sources.contains(p.as_str()))
        {
            return Some(found);
        }
        // Try each candidate file's explicit `source_root` first (when provided by layout
        // linking), falling back to inferring `source_root` from `(src_path, file.module)`.
        for &src_path in sources {
            let Some(file) = self.files.get(src_path) else {
                continue;
            };
            let project_scoped = file.module.contains("::");
            let inferred_root: Option<std::path::PathBuf> = if !file.source_root.is_empty() {
                Some(std::path::PathBuf::from(&file.source_root))
            } else {
                let rel_mod = file
                    .module
                    .split_once("::")
                    .map_or(file.module.as_str(), |(_, tail)| tail);
                if rel_mod.starts_with('@') || rel_mod.is_empty() {
                    None
                } else {
                    let is_pkg_init = matches!(
                        src_path.rsplit('/').next(),
                        Some("__init__.py" | "__init__.pyi" | "mod.rs" | "lib.rs" | "main.rs")
                    );
                    let segments = rel_mod.split('.').count() + usize::from(is_pkg_init);
                    let mut root = Path::new(src_path);
                    let mut ok = true;
                    for _ in 0..segments {
                        match root.parent() {
                            Some(p) => root = p,
                            None => {
                                ok = false;
                                break;
                            }
                        }
                    }
                    ok.then(|| root.to_path_buf())
                }
            };
            let Some(src_root) = inferred_root else {
                continue;
            };
            if project_scoped {
                let project_root = src_root.parent().unwrap_or(&src_root);
                if !project_root.as_os_str().is_empty()
                    && !Path::new(path).starts_with(project_root)
                {
                    continue;
                }
            }
            if let Some(found) = indexed_path(&self.checkout, &src_root, expr)
                .filter(|p| sources.contains(p.as_str()))
            {
                return Some(found);
            }
        }
        None
    }

    /// Say whether a site stands in code of another programming language than its target,
    /// and whether Codalu models a binding between the two for this target.
    ///
    /// Code in one language uses code in another only through a binding layer. Codalu
    /// models one: a Rust item exported to Python with PyO3, used from a Python file. A
    /// site in another language without such a binding is a candidate only because the
    /// name is the same, as `items.is_empty()` in a Rust file is for a Python method
    /// `is_empty`. Its answer stays what the site's own rules gave; the two flags let a
    /// client tell the two kinds apart.
    ///
    /// Args:
    /// - `plan`: The query's plan.
    /// - `file`: The file of the site.
    ///
    /// Returns:
    /// `None` when the site's file and the file that defines the target share a runtime
    /// (`Language::same_runtime`), when one of the two is no programming language, and
    /// when this view does not define the target. Otherwise `Some(bound)`: `bound` is true
    /// when the target has names exported to Python and the site's file is Python. The
    /// plan takes those names from this view and from the comparison view, so in a query
    /// over two views an export of either one binds the sites of both.
    fn foreign_site(&self, plan: &ImpactPlan<'_>, file: &File) -> Option<bool> {
        let (defined_in, _) = self.defs.get(plan.target)?;
        let target_language = self.files.get(defined_in)?.language;
        if file.language.same_runtime(target_language)? {
            return None;
        }
        Some(file.language.is_python() && plan.python.spellings().next().is_some())
    }

    /// Classify one candidate site into an impact result row.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `path`: Indexed path of the file containing `s`.
    /// - `f`: File at `path`.
    /// - `s`: Candidate site to classify.
    /// - `indexed_table`: Callback table ID if `s` is a matched indexed call.
    /// - `query_cache`: Per-file type lookup cache.
    ///
    /// Returns:
    /// Formatted JSON row for the site, or `None` when the site is irrelevant. A row for
    /// a site in another programming language than the target's has `foreign` true and
    /// `bound` as `foreign_site` gives it.
    fn classify_site(
        &self,
        plan: &ImpactPlan<'_>,
        path: &str,
        f: &File,
        s: &Site,
        indexed_table: Option<&String>,
        query_cache: &mut types::QueryCache,
    ) -> Option<Value> {
        let scope = f.facts.scope_name(s.scope);
        if matches!(s.kind, SiteKind::Assign | SiteKind::Return) {
            return None;
        }
        let direct = self.direct(path, f, s);
        let mut kind = if s.kind == SiteKind::Receiver {
            SiteKind::Reference
        } else {
            s.kind
        };
        let recv = s.expr.rsplit_once('.').map(|p| p.0);
        let mut claims = vec![];
        let mut origins = vec![];
        let target_kind = self.unit_kind(plan.target).unwrap_or(plan.unit.kind);
        if (target_kind == "set" && kind != SiteKind::Write)
            || (target_kind == "delete" && kind != SiteKind::Delete)
            || (target_kind == "get"
                && matches!(kind, SiteKind::Write | SiteKind::Delete)
                && f.facts.scoping.is_none())
        {
            return None;
        }
        let closes_argument = plan.closing.is_some() && plan.closing == self.library_name(&direct);
        let config = unscoped(&f.module).starts_with("@config/");
        let (answer, reason) = if f.language.is_c_family() {
            let (use_kind, answer) = self.classify_by_name(plan, f, s)?;
            kind = use_kind;
            answer
        } else if matches!(s.kind, SiteKind::SourcePath | SiteKind::Include) {
            let source = self.resolve_source_path(path, config, &s.expr, &plan.sources)?;
            let reason = if s.kind == SiteKind::Include {
                format!("{}! embeds {source}", s.args[0])
            } else {
                format!("configuration names source file {source}")
            };
            ("unknown", reason)
        } else if config
            && self.qualified_config_names
            && (s.kind == SiteKind::Lookup
                || s.kind == SiteKind::Text
                    && (!s.expr.contains('.')
                        || direct != plan.target && !plan.classes.contains(direct.as_str())))
        {
            return None;
        } else if plan.python.in_file(path).is_some()
            && let Some((export, operation)) = plan.python.candidate(&s.expr, &direct, s.kind)
        {
            kind = operation;
            if self
                .defs
                .get(&direct)
                .is_some_and(|(p, _)| p.ends_with(".py"))
                && self.binding(f, scope, &s.expr).is_none()
                && !matches!(
                    s.kind,
                    SiteKind::Text | SiteKind::Lookup | SiteKind::NameInText
                )
            {
                (
                    "ruled_out",
                    format!("resolves to Python definition {direct}"),
                )
            } else if s.access != Access::Path
                && !matches!(
                    operation,
                    SiteKind::Construct
                        | SiteKind::Select
                        | SiteKind::Import
                        | SiteKind::Text
                        | SiteKind::Lookup
                        | SiteKind::NameInText
                )
                && let Some(recv_expr) = recv
                && {
                    let ev = self.evidence(f, scope, recv_expr);
                    !ev.types.is_empty()
                        && ev.types.iter().all(|ty| {
                            self.python_instance(ty)
                                && !plan.python.class_names().contains(last(bare(ty)))
                                && (self.member(ty, last(&s.expr)).is_some()
                                    || self.lacks(ty, last(&s.expr), false))
                        })
                }
            {
                (
                    "ruled_out",
                    format!(
                        "receiver resolves to pure-Python type for {}",
                        last(&s.expr)
                    ),
                )
            } else {
                (
                    "unknown",
                    format!(
                        "possible {} export {} in Python",
                        export.library, export.name
                    ),
                )
            }
        } else if s.kind == SiteKind::Macro {
            let reason = s.args.first().map_or_else(
                || "name in unexpanded macro input".to_owned(),
                |source| format!("possible callback in #[{source}]"),
            );
            ("unknown", reason)
        } else if s.kind == SiteKind::Text || s.kind == SiteKind::Lookup {
            ("unknown", "text candidate".into())
        } else if plan.unit.kind == "module" && s.kind != SiteKind::NameInText {
            if !matches!(s.kind, SiteKind::Import | SiteKind::Alias) {
                return None;
            }
            let raw = relative_in(f, path, scope, &s.expr);
            if raw != plan.target
                && !raw
                    .strip_prefix(plan.target)
                    .is_some_and(|tail| tail.starts_with('.'))
                && direct != plan.target
                && parent(&direct) != plan.target
            {
                return None;
            }
            (
                "reaches",
                if f.language.is_rust() {
                    "Rust import names module"
                } else if f.facts.scoping.is_some() {
                    "import names a declaration of the file"
                } else {
                    "import executes module"
                }
                .into(),
            )
        } else if plan.module_getattr
            && matches!(
                s.kind,
                SiteKind::Import | SiteKind::Alias | SiteKind::Read | SiteKind::Call
            )
            && {
                let raw = if matches!(s.kind, SiteKind::Import | SiteKind::Alias) {
                    relative_in(f, path, scope, &s.expr)
                } else {
                    direct.clone()
                };
                parent(&raw) == parent(plan.target)
                    && !self.is_defined_in_module(parent(plan.target), &raw)
            }
        {
            (
                "reaches",
                format!("module __getattr__ for {}", last(&s.expr)),
            )
        } else if plan.module_getattr
            && matches!(s.kind, SiteKind::Read | SiteKind::Call)
            && ((parent(&direct) == parent(plan.target)
                && self.is_defined_in_module(parent(plan.target), &direct))
                || recv.is_some_and(|r| {
                    self.resolve(f, scope, r) == parent(plan.target)
                        && self.is_defined_in_module(
                            parent(plan.target),
                            &join(parent(plan.target), last(&s.expr)),
                        )
                }))
        {
            ("ruled_out", format!("resolves to module member {direct}"))
        } else if plan.module_getattr
            && matches!(s.kind, SiteKind::Read | SiteKind::Call)
            && matches!(
                direct.as_str(),
                "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
            )
            && s.args
                .first()
                .is_some_and(|arg| self.resolve(f, scope, arg) == parent(plan.target))
        {
            (
                "unknown",
                format!("dynamic attribute lookup on {}", parent(plan.target)),
            )
        } else if plan.module_getattr || s.kind == SiteKind::Import {
            return None;
        } else if f.facts.scoping.is_some() && s.kind != SiteKind::NameInText {
            let (use_kind, answer) = self.classify_scoped(plan, f, s, query_cache)?;
            kind = use_kind;
            if answer.0 == "unknown"
                && let Some(recv) = recv
            {
                let evidence = self.evidence(f, scope, recv);
                claims = evidence.claims;
                origins = evidence.origins;
            }
            answer
        } else if let Some(table) = indexed_table {
            (
                "unknown",
                format!("callback registered in mutable table {table}"),
            )
        } else if s.kind == SiteKind::Call && plan.hooks.contains(direct.as_str()) {
            kind = SiteKind::Implicit;
            let answer = if self.indirect.hooks[&direct].definite {
                "reaches"
            } else {
                "unknown"
            };
            (answer, format!("dataclass initializer of {direct}"))
        } else if let Some(raw_trait) = &s.qualifier
            && let Some(raw_recv) = recv
        {
            let resolved_trait = self.resolve_name(f, scope, raw_trait, true);
            let resolved_recv = self.resolve_name(f, scope, raw_recv, true);
            let method_name = last(&s.expr);
            if !self.bases.contains_key(&resolved_recv) {
                if self.bases.contains_key(&resolved_trait) {
                    self.dispatch(&resolved_trait, plan.target)
                } else {
                    (
                        "unknown",
                        format!("unresolved UFCS <{raw_recv} as {raw_trait}>"),
                    )
                }
            } else {
                let selected = self
                    .trait_impl_methods
                    .get(&(
                        resolved_recv.clone(),
                        resolved_trait.clone(),
                        method_name.to_owned(),
                    ))
                    .cloned()
                    .or_else(|| self.member(&resolved_trait, method_name));
                if selected.as_deref() == Some(plan.target) {
                    (
                        "reaches",
                        format!("<{resolved_recv} as {resolved_trait}>::{method_name}"),
                    )
                } else if plan.class == resolved_trait
                    && last(plan.target) == method_name
                    && let Some(ref impl_id) = selected
                    && self
                        .obligations
                        .contains_key(&(impl_id.clone(), plan.target.to_owned()))
                {
                    (
                        "reaches",
                        format!("UFCS calls {impl_id} implementing {}", plan.target),
                    )
                } else if let Some(other_id) = selected {
                    ("ruled_out", format!("UFCS selects {other_id}"))
                } else if self.bases.contains_key(&resolved_trait) {
                    (
                        "ruled_out",
                        format!("UFCS selects {resolved_trait}::{method_name}"),
                    )
                } else {
                    (
                        "unknown",
                        format!("unresolved UFCS <{raw_recv} as {raw_trait}>"),
                    )
                }
            }
        } else if matches_target(&direct, plan.target) {
            if kind == SiteKind::Alias {
                kind = SiteKind::Import;
            }
            if plan.unit.kind == "class" && kind == SiteKind::Call {
                kind = SiteKind::Construct;
            }
            ("reaches", direct)
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && plan.decorated_callables.contains(direct.as_str())
        {
            ("reaches", format!("callable decorator on {direct}"))
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && let Some(recv_expr) = recv
            && plan
                .decorated_callables
                .iter()
                .any(|dc| last(dc) == last(&s.expr))
            && let Some(dec_res) = {
                let ev = self.evidence(f, scope, recv_expr);
                let mut best: Option<(&'static str, String)> = None;
                for t in &ev.types {
                    let cand = if let Some(id) = self.member(t, last(&s.expr)) {
                        if plan.decorated_callables.contains(id.as_str()) {
                            Some(("reaches", format!("callable decorator on {id}")))
                        } else {
                            None
                        }
                    } else if self.providers.get(t).is_some_and(|ps| {
                        ps.iter().any(|c| {
                            self.member(c, last(&s.expr))
                                .is_some_and(|id| plan.decorated_callables.contains(id.as_str()))
                        })
                    }) {
                        Some(("covered", format!("callable decorator via {t}")))
                    } else if types::is_top_scalar(t) {
                        Some(("unknown", "possible callable decorator on receiver".into()))
                    } else {
                        None
                    };
                    if let Some(c) = cand
                        && best.as_ref().is_none_or(|b| rank(c.0) > rank(b.0))
                    {
                        best = Some(c);
                    }
                }
                if best.is_some() {
                    claims = ev.claims;
                    origins = ev.origins;
                }
                best
            }
        {
            dec_res
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && plan.metaclass_targets.contains(direct.as_str())
        {
            kind = SiteKind::Construct;
            ("reaches", format!("metaclass construction of {direct}"))
        } else if plan.classes.contains(direct.as_str())
            && (!plan.ctor
                || matches!(
                    s.kind,
                    SiteKind::Call
                        | SiteKind::NameInText
                        | SiteKind::Reference
                        | SiteKind::Read
                        | SiteKind::Decorate
                ))
        {
            if s.kind != SiteKind::NameInText {
                kind = if plan.ctor && s.kind == SiteKind::Call {
                    SiteKind::Construct
                } else if s.kind == SiteKind::Decorate {
                    SiteKind::Decorate
                } else {
                    SiteKind::Select
                };
            }
            ("reaches", direct)
        } else if s.access == Access::Path && self.defs.contains_key(&direct) {
            if self
                .obligations
                .contains_key(&(direct.clone(), plan.target.into()))
            {
                ("reaches", format!("{direct} implements {}", plan.target))
            } else if self
                .obligations
                .contains_key(&(plan.target.into(), direct.clone()))
            {
                // Trait::method(receiver) names the declaration. It does
                // not select the default body over an implementation.
                ("covered", direct)
            } else {
                ("ruled_out", format!("qualified path resolves to {direct}"))
            }
        } else if s.access == Access::Method
            && plan.unit.kind == "function"
            && self
                .defs
                .get(plan.target)
                .is_some_and(|(p, _)| self.files[p].language.is_rust())
        {
            (
                "ruled_out",
                "Rust method syntax cannot call a free function".into(),
            )
        } else if s.kind == SiteKind::NameInText {
            return None;
        } else if plan.select
            && matches!(s.kind, SiteKind::Reference | SiteKind::Read)
            && self
                .types_cached(query_cache, f, scope, &s.expr)
                .iter()
                .any(|k| plan.classes.contains(k.as_str()))
        {
            kind = SiteKind::Select;
            ("reaches", "concrete value".into())
        } else if plan.ctor
            && f.language.is_js_ts()
            && s.kind == SiteKind::Call
            && s.access != Access::New
            && s.expr != "super"
        {
            // JavaScript constructs a class with `new` or `super()` only. A function that is
            // called and constructs one has a site of its own.
            return None;
        } else if plan.member == "constructor"
            && s.kind == SiteKind::Call
            && s.expr == "super"
            && f.language.is_js_ts()
        {
            kind = SiteKind::Construct;
            self.super_dispatch(&join(&f.module, parent(scope)), plan.target)
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && let Some(super_cls) = self.super_target_class(f, scope, &s.expr)
        {
            kind = SiteKind::Construct;
            self.super_dispatch(&super_cls, plan.target)
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && let Some((_, bindings)) = self.value_binding(f, scope, &s.expr)
        {
            kind = SiteKind::Construct;
            let types = self.types_cached(query_cache, f, scope, &s.expr);
            let shadowed_import = self.import_shadows_binding(f, scope, &s.expr)
                && !self.binding(f, scope, &s.expr).is_some_and(|(key, _)| {
                    let mut any = false;
                    let all_non_ctor = f
                        .facts
                        .imports
                        .get(key)
                        .into_iter()
                        .chain(f.facts.alternatives.get(key).into_iter().flatten())
                        .all(|raw| {
                            any = true;
                            let dest = self.expand(&relative_in(f, path, parent(key), raw));
                            !plan.classes.contains(dest.as_str())
                                && self.unit(&dest).is_some_and(|u| {
                                    u.kind != "class" && !self.bases.contains_key(&dest)
                                })
                                && !plan.python.class_names().contains(last(&dest))
                        });
                    any && all_non_ctor
                });
            if f.language.is_python() && !shadowed_import && self.instance_only(&s.expr, &types) {
                return None;
            }
            if f.language.is_python()
                && plan.python.class_names().is_empty()
                && !shadowed_import
                && !calls::accepts(plan.unit, s, f.language)
                && last(&s.expr) != "cls"
                && types.iter().all(|t| {
                    !plan.classes.contains(t.as_str()) && types::unwrap_type_of(self, t).is_none()
                })
                && plan.classes.iter().all(|c| self.plain_constructor(c))
            {
                return None;
            }
            if !plan.python.class_names().is_empty() {
                if self.pyo3_ctor_match(plan, &s.expr, &types, bindings) || shadowed_import {
                    (
                        "unknown",
                        format!("possible PyO3 export {} in Python", plan.class),
                    )
                } else {
                    return None;
                }
            } else if types.iter().any(|t| {
                self.classify_type_wrapper(t, &plan.classes).0
                    || (s.expr == "cls" && plan.classes.contains(t.as_str()))
            }) {
                ("reaches", "declared class value".into())
            } else if f.language.is_python()
                && !shadowed_import
                && self.callable_cannot_construct(&types, &plan.classes)
            {
                // The annotation is trusted here, so the answer carries its claims.
                let evidence = self.evidence(f, scope, &s.expr);
                claims = evidence.claims;
                origins = evidence.origins;
                let mut returns: Vec<&str> = types
                    .iter()
                    .filter_map(|ty| types::kept_callable_return(ty))
                    .flatten()
                    .collect();
                returns.sort_unstable();
                returns.dedup();
                (
                    "ruled_out",
                    format!("callable returns {}", returns.join(" or ")),
                )
            } else {
                ("unknown", "construction through value".into())
            }
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && f.language.is_python()
            && s.expr.contains(['.', '[', '('])
            && !self.defs.contains_key(&direct)
            && let Some(ctor_hit) = {
                let types = self.types_cached(query_cache, f, scope, &s.expr);
                let exact_type = types
                    .iter()
                    .any(|t| self.classify_type_wrapper(t, &plan.classes).0);
                let pyo3_wrap = self.pyo3_ctor_match(plan, &s.expr, &types, &[]);
                let any_type_wrap = types
                    .iter()
                    .any(|t| self.classify_type_wrapper(t, &plan.classes).1);
                let untyped_class_field = types.iter().any(|t| types::is_top_scalar(t))
                    && s.expr.rsplit_once('.').is_some_and(|(recv_expr, field)| {
                        self.types_cached(query_cache, f, scope, recv_expr)
                            .iter()
                            .any(|raw_rt| {
                                let rts: Vec<&str> = types::unwrap_type_of(self, raw_rt)
                                    .unwrap_or_else(|| vec![raw_rt.as_str()]);
                                rts.into_iter().any(|rt| {
                                    self.ancestors(rt).iter().any(|anc| {
                                        self.defs.get(anc).is_some_and(|(p, i)| {
                                            let anc_facts = &self.files[p].facts;
                                            anc_facts.types.contains_key(&join(
                                                &anc_facts.units[*i].name,
                                                field,
                                            ))
                                        })
                                    }) || self
                                        .readable_member(rt, field)
                                        .is_some_and(|m_id| self.unit_kind(&m_id) == Some("get"))
                                })
                            })
                    });
                if exact_type && plan.python.class_names().is_empty() {
                    Some(("reaches", "declared class value".into()))
                } else if pyo3_wrap {
                    Some((
                        "unknown",
                        format!("possible PyO3 export {} in Python", plan.class),
                    ))
                } else if any_type_wrap || untyped_class_field {
                    Some(("unknown", "construction through value".into()))
                } else {
                    None
                }
            }
        {
            kind = SiteKind::Construct;
            ctor_hit
        } else if plan.ctor
            && plan.python.in_file(path).is_none()
            && s.kind == SiteKind::Call
            && plan.names.contains(calls::spelling(&s.expr))
            && calls::spelling(&s.expr) != plan.member
            && !self.defs.contains_key(&direct)
        {
            kind = SiteKind::Construct;
            ("unknown", format!("unresolved constructor {direct}"))
        } else if plan.python.in_file(path).is_some() && !plan.callable {
            return None;
        } else if plan.member_target {
            let ctx = SiteContext {
                path,
                file: f,
                scope,
                site: s,
                direct: &direct,
                recv,
                closes_argument,
            };
            let (ans, rsn, c, o) = self.classify_member_site(plan, &ctx, query_cache)?;
            claims = c;
            origins = o;
            (ans, rsn)
        } else if plan.python.in_file(path).is_some() {
            return None;
        } else if self.defs.contains_key(&direct) && self.binding(f, scope, &s.expr).is_none() {
            ("ruled_out", format!("resolves to {direct}"))
        } else if let Some((home, around)) = plan.confined
            && !(path == home && site_is_inside(f, s, around))
        {
            (
                "ruled_out",
                format!("{} is only called inside {around}", plan.member),
            )
        } else {
            // A parameter called `run` could hold the target function.
            // Its *value type*, when concrete, can tell us otherwise (unless shadowed by an import).
            let concrete = if plan.unit.kind == "function"
                && plan.unit.decorators.is_empty()
                && path.ends_with(".py")
                && self
                    .defs
                    .get(plan.target)
                    .is_some_and(|(p, _)| p.ends_with(".py"))
                && (recv.is_some()
                    || (self.binding(f, scope, &s.expr).is_some()
                        && !self.import_shadows_binding(f, scope, &s.expr)))
            {
                let evidence = self.evidence(f, scope, recv.unwrap_or(&s.expr));
                claims = evidence.claims;
                origins = evidence.origins;
                !evidence.types.is_empty()
                    && !evidence
                        .types
                        .iter()
                        .all(|ty| matches!(ty.as_str(), "None" | "NoneType"))
                    && evidence.types.iter().all(|ty| match recv {
                        Some(_) => self.bound_method(ty, last(&s.expr)),
                        None => self.python_instance(ty),
                    })
            } else {
                false
            };
            if concrete {
                (
                    "ruled_out",
                    if recv.is_some() {
                        "receiver selects a bound method"
                    } else {
                        "local value has an instance type incompatible with a free function"
                    }
                    .into(),
                )
            } else {
                (
                    "unknown",
                    format!("cannot establish destination of {}", s.expr),
                )
            }
        };
        let (answer, reason) = if !plan.present && matches!(answer, "covered" | "reaches") {
            (
                "unknown",
                "target exists only in the comparison view".into(),
            )
        } else {
            (answer, reason)
        };
        let mut row = self.location(path, s);
        row["target"] = json!(plan.target);
        row["kind"] = json!(kind);
        row["answer"] = json!(answer);
        row["reason"] = json!(reason);
        row["expression"] = json!(s.expr);
        if let Some(bound) = self.foreign_site(plan, f) {
            row["foreign"] = json!(true);
            row["bound"] = json!(bound);
        }
        if !claims.is_empty() {
            row["claim"] = claims[0].clone();
            row["claims"] = json!(claims);
        }
        if answer == "unknown" && !origins.is_empty() {
            row["origins"] = json!(origins);
        }
        if answer == "covered" {
            row["declaration"] = json!(reason);
        }
        if !s.args.is_empty()
            && matches!(
                s.kind,
                SiteKind::NameInText | SiteKind::Lookup | SiteKind::SourcePath
            )
        {
            row["key_path"] = json!(s.args[0]);
            row["arguments"] = json!(s.args[1..]);
            row["owner"] = json!({"path":path,"key_path":s.args[0]});
        }
        Some(row)
    }

    /// Find all candidate impact sites for `target` across review-scope files in this view.
    ///
    /// Uses Rayon's global thread pool to scan files in parallel. The rows found in the files
    /// come first, in `View::paths` order. The rows for transfer hand-overs follow them.
    /// For a diff between two snapshots, call `impact` in both directions
    /// (`new.impact(t, .., &old)` and `old.impact(t, .., &new)`) and keep each result paired
    /// with its own view.
    ///
    /// Key behaviors:
    /// - Language conventions (e.g. `__iter__`) return an empty list because they are
    ///   reviewed once per implementation via [`View::bindings`], not at every call site.
    /// - When `target` exists only in `other` (removed in `self`), any `"reaches"` or
    ///   `"covered"` hit is downgraded to `"unknown"`.
    /// - Concrete class selections are included as `select` rows when `target` implements an
    ///   undocumented declaration, implements any declaration and `selectors` is true, or is
    ///   a member `__call__`. Direct transfer hand-overs to a documented declaration are
    ///   included only when `selectors` is true, also for a member `__call__`.
    /// - A class referenced from configuration keeps its textual location and `key_path`
    ///   even when the queried target is its constructor.
    ///
    /// Args:
    /// - `target`: Exact qualified target ID present in at least one of `self` or `other`.
    /// - `selectors`: Include concrete class selections and hand-overs even when the
    ///   declaration is documented.
    /// - `other`: Companion snapshot for cross-edit lookups, or `self` for a single-view query.
    ///
    /// Returns:
    /// Classified JSON rows (`target`, `kind`, `answer`, `reason`, `expression`, location,
    /// and optional `declaration`, `claim`/`claims`, `origins`, `key_path`/`arguments`,
    /// and `foreign`/`bound` for a site in another programming language than the target's).
    /// An empty list does not clear any coverage gaps in `View::gaps`.
    pub fn impact(&self, target: &str, selectors: bool, other: &Self) -> Vec<Value> {
        let Some(plan) = self.plan_impact(target, selectors, other) else {
            return vec![];
        };
        let per_file: Vec<Vec<Value>> = (0..self.paths.len())
            .into_par_iter()
            .map(|i| self.impact_file(&plan, i))
            .collect();
        let mut out = vec![];
        for rows in per_file {
            out.extend(rows);
        }
        if plan.select {
            for ((implementation, decl), witnesses) in self.obligations.iter() {
                if implementation != target
                    || !selectors && self.unit(decl).is_some_and(|u| !u.doc.is_empty())
                {
                    continue;
                }
                for w in witnesses {
                    let Witness::Transfer { file, site } = w else {
                        continue;
                    };
                    let mut row = self.transfer_location(*file, *site);
                    let Some(path) = row["path"].as_str() else {
                        continue;
                    };
                    if !self.files[path].review
                        || out.iter().any(|s| {
                            s["kind"] == "select" && s["path"] == path && s["start"] == row["start"]
                        })
                    {
                        continue;
                    }
                    row["target"] = json!(target);
                    row["kind"] = json!(SiteKind::Select);
                    row["answer"] = json!("reaches");
                    row["reason"] = json!(format!("hand-over to {decl}"));
                    out.push(row);
                }
            }
        }
        out
    }
}

/// Check whether `ident` appears as a whole identifier token inside `expr`, preventing
/// false substring matches such as matching `"Id"` inside `"get_node_id"`. A letter or digit
/// outside ASCII is an identifier character too.
///
/// Args:
/// - `expr`: Raw deferred initializer expression (without leading `'='`).
/// - `ident`: Identifier spelling to look for.
///
/// Returns:
/// `true` when `ident` occurs bounded on both sides by non-identifier characters.
fn contains_ident_token(expr: &str, ident: &str) -> bool {
    if ident.is_empty() {
        return false;
    }
    let is_id = |c: char| c.is_alphanumeric() || c == '_';
    expr.char_indices().any(|(start, _)| {
        expr[start..]
            .strip_prefix(ident)
            .is_some_and(|rest| !expr[..start].ends_with(is_id) && !rest.starts_with(is_id))
    })
}

/// Rank competing receiver dispatch answers so a conservative reason to review
/// a site always wins over a narrower exclusion (`reaches > unknown > covered > ruled_out`).
///
/// Args:
/// - `s`: Dispatch answer string for one candidate receiver type.
///
/// Returns:
/// Priority from 3 (`"reaches"`) down to 0 (`"ruled_out"` or any unrecognized string).
fn rank(s: &str) -> u8 {
    match s {
        "reaches" => 3,
        "unknown" => 2,
        "covered" => 1,
        _ => 0,
    }
}
