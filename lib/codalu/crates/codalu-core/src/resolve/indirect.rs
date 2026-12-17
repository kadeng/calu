//! Track indirect call relationships and non-local bindings whose target can change
//! without editing either the caller or the callee.
//!
//! Covers four mechanisms that tie symbols together outside direct call expressions:
//! - Conditional import/value aliases with multiple branches (passed in from `exports`).
//! - Native-to-Python exports (such as PyO3 `#[pyfunction]`/`#[pyclass]`/`__call__`).
//! - Module-level literal callback tables (`HANDLERS = {"a": fn}` invoked as `HANDLERS[k]()`).
//! - Python `@dataclass` generated initializers invoking `__post_init__`.
//!
//! All tables are derived per [`View`] so [`View::changes`] detects when a redirect,
//! rename, or decorator option changes an indirect target even if both endpoints' bodies
//! stayed identical.

use super::{Map, Set, View, join, parent};
use serde_json::{Value, json};

/// A generated `__post_init__` hook invoked by a Python dataclass constructor.
pub(super) struct Hook {
    /// Qualified `__post_init__` method selected on the constructed class.
    pub target: String,
    /// True when `@dataclass` is the sole decorator with unambiguous `init` options;
    /// false when another decorator or `**kwargs` option could alter or suppress the call.
    pub definite: bool,
}

/// Indirect call targets and binding-change table for one [`View`].
///
/// `hooks` and `tables` answer impact/callee queries; `bindings` records a uniform
/// `(registration_key -> targets)` snapshot diffed by [`Indirect::changes`].
#[derive(Default)]
pub(super) struct Indirect {
    /// Qualified class ID to the `__post_init__` hook its generated initializer calls.
    pub hooks: Map<String, Hook>,
    /// Qualified table variable ID to the defined callbacks in its literal initializer.
    pub tables: Map<String, Set<String>>,
    /// Uniform binding keys (conditional aliases, Python exports, table entries, hooks)
    /// to their resolved target IDs in this view, used for diffing in [`View::changes`].
    bindings: Map<String, Set<String>>,
}

impl Indirect {
    /// Collect all indirect targets and binding entries after imports, bases, and MROs are linked.
    ///
    /// Args:
    /// - `view`: Snapshot with definitions, aliases, Python exports, and method lookup order.
    /// - `conditional`: Ambiguous alias keys mapped to their expanded terminal destinations.
    ///
    /// Returns:
    /// Populated `Indirect` tables for impact lookup and cross-snapshot diffing.
    pub fn collect(view: &View, conditional: Map<String, Set<String>>) -> Self {
        let mut result = Self {
            bindings: conditional,
            ..Self::default()
        };
        for file in view.files.values() {
            for (local, raw) in &file.facts.python_exports {
                let id = join(&file.module, local);
                let export = view
                    .python_export(&id)
                    .unwrap_or(std::borrow::Cow::Borrowed(raw));
                let name = format!(
                    "{} {} {:?} {}",
                    export.library,
                    parent(&id),
                    export.operation,
                    export.name
                );
                result.bindings.entry(name).or_default().insert(id.clone());
                // Also bind a PyO3 `__call__` method under its owning `#[pyclass]` export
                // key so renaming or removing the class surfaces `__call__` in `View::changes`.
                if export.operation == crate::PythonOperation::Callable
                    && export.name == "__call__"
                    && let Some(class_export) = view.python_class_export(&id)
                {
                    let class_key = format!(
                        "{} {} {:?} {}",
                        class_export.library,
                        parent(&id),
                        class_export.operation,
                        class_export.name
                    );
                    result.bindings.entry(class_key).or_default().insert(id);
                }
            }
            for (table, items) in &file.facts.callback_tables {
                let id = join(&file.module, table);
                for (key, raw) in items {
                    let target = view.resolve(file, "", raw);
                    if view.defs.contains_key(&target) {
                        result
                            .tables
                            .entry(id.clone())
                            .or_default()
                            .insert(target.clone());
                        result
                            .bindings
                            .entry(format!("{id}[{key}]"))
                            .or_default()
                            .insert(target);
                    }
                }
            }
        }
        if view.defs.keys().any(|id| id.ends_with(".__post_init__")) {
            for class in view.bases.keys() {
                // Python's `@dataclass` generates `base.__init__` when `base` is decorated,
                // and only emits a call to `self.__post_init__(...)` if `base` (or its own
                // ancestors) defines `__post_init__`. A plain subclass adding `__post_init__`
                // on top of a dataclass base without one is never called; when `base` does
                // have one, `base.__init__` dynamically dispatches to `class`'s override (`target`).
                if let Some(target) = view.member(class, "__post_init__")
                    && let Some((base, options)) = generated_initializer(view, class)
                    && view.member(&base, "__post_init__").is_some()
                {
                    result
                        .bindings
                        .entry(format!("{class}().__post_init__"))
                        .or_default()
                        .insert(target.clone());
                    result.hooks.insert(
                        class.clone(),
                        Hook {
                            target,
                            definite: options.definite,
                        },
                    );
                }
            }
        }
        result
    }

    /// Diff indirect binding registrations against `old` and add every changed target
    /// to `targets` for caller impact lookup.
    ///
    /// When both `old` and `self` map a key to at most one target, emits a single
    /// `{"name", "old", "new"}` row (using `null` for absence); when either side holds
    /// multiple targets, emits one row per ID in the symmetric difference.
    ///
    /// Args:
    /// - `old`: Indirect tables from the earlier snapshot.
    /// - `bindings`: Output list to extend with binding diff rows.
    /// - `targets`: Candidate target set to extend with every added or removed destination.
    pub fn changes(&self, old: &Self, bindings: &mut Vec<Value>, targets: &mut Set<String>) {
        let empty = Set::new();
        for name in old
            .bindings
            .keys()
            .chain(self.bindings.keys())
            .collect::<Set<_>>()
        {
            let a = old.bindings.get(name).unwrap_or(&empty);
            let b = self.bindings.get(name).unwrap_or(&empty);
            if a == b {
                continue;
            }
            targets.extend(a.symmetric_difference(b).cloned());
            if a.len() <= 1 && b.len() <= 1 {
                bindings.push(json!({"name":name,"old":a.first(),"new":b.first()}));
            } else {
                for id in a.symmetric_difference(b) {
                    bindings.push(json!({"name":name,"old":a.get(id),"new":b.get(id)}));
                }
            }
        }
    }
}

/// Parsed options of a Python `@dataclasses.dataclass` decorator that affect generated
/// constructors and `__post_init__` hooks.
pub(super) struct Dataclass {
    /// True unless `init=False` was passed explicitly (non-literal expressions stay `true`).
    pub init: bool,
    /// True when `kw_only=True` was passed to `@dataclass(...)`.
    pub keyword_only: bool,
    /// True only when `init` is omitted or `True`, no `**kwargs` option was passed, and
    /// `@dataclass` is the sole decorator on the class.
    pub definite: bool,
}

/// Check whether `class` is directly decorated with `dataclasses.dataclass` (resolved
/// through this view's imports) and extract its constructor-relevant options.
///
/// Does not walk base classes; use [`generated_initializer`] to resolve inheritance.
///
/// Args:
/// - `view`: Linked class and decorator definitions.
/// - `class`: Qualified class ID to inspect.
///
/// Returns:
/// Parsed [`Dataclass`] options when `class` carries `@dataclasses.dataclass`, or `None`.
pub(super) fn dataclass(view: &View, class: &str) -> Option<Dataclass> {
    let (path, index) = view.defs.get(class)?;
    let file = &view.files[path];
    let unit = &file.facts.units[*index];
    for decorator in &unit.decorators {
        let id = view.resolve(file, parent(&unit.name), decorator);
        if view.library_name(&id) != Some("dataclasses.dataclass") {
            continue;
        }
        let options = file
            .facts
            .decorator_keywords
            .get(&(unit.name.clone(), decorator.clone()));
        let init = options.and_then(|k| k.get("init")).map(String::as_str);
        return Some(Dataclass {
            init: init != Some("False"),
            keyword_only: options.is_some_and(|k| k.get("kw_only").is_some_and(|v| v == "True")),
            definite: matches!(init, None | Some("True"))
                && !options.is_some_and(|k| k.contains_key(""))
                && unit.decorators.len() == 1,
        });
    }
    None
}

/// Find the nearest class in `class`'s MRO that supplies a dataclass-generated `__init__`.
///
/// Stops and returns `None` if `class` itself or any closer ancestor defines a handwritten
/// `__init__`, matching Python's `@dataclass` rule that an explicit `__init__` prevents
/// generating (or inheriting) a generated one.
///
/// Args:
/// - `view`: Linked definitions and class lookup order.
/// - `class`: Qualified ID of the class being constructed.
///
/// Returns:
/// `(generating_class_id, Dataclass)` for the inherited or direct dataclass initializer,
/// or `None` if a handwritten or non-dataclass initializer applies.
pub(super) fn generated_initializer(view: &View, class: &str) -> Option<(String, Dataclass)> {
    for base in view.ancestors(class).iter() {
        if view.defs.contains_key(&join(base, "__init__")) {
            return None;
        }
        if let Some(options) = dataclass(view, base)
            && options.init
        {
            return Some((base.clone(), options));
        }
    }
    None
}
