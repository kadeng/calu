//! Connect callers to targets selected outside the call expression.
//!
//! A dataclass may call a post-init method from a generated constructor.
//! A dictionary literal may register a callback used later as `items[key]()`.
//! Keep both relationships local to the view. Redirecting an import can
//! change either one without editing the callers or the targets.

use super::{Map, Set, View, join, parent};
use serde_json::{Value, json};

/// One generated call. Decorator arguments can leave its existence uncertain.
pub(super) struct Hook {
    /// Method the constructed class would select.
    pub target: String,
    /// False for an unresolved option or another wrapper on the class.
    pub definite: bool,
}

/// Targets reached by construction, lookup or a conditional alias, with names for
/// reporting changes to the bindings that introduced them.
#[derive(Default)]
pub(super) struct Indirect {
    /// Class ID to the hook its generated initializer calls.
    pub hooks: Map<String, Hook>,
    /// Dictionary ID to the known callbacks in its literal initializers.
    pub tables: Map<String, Set<String>>,
    /// Registered name (including the key) to possible targets in this view.
    bindings: Map<String, Set<String>>,
}

impl Indirect {
    /// Resolve class decorators and callbacks after imports and bases are linked.
    ///
    /// Args:
    /// - `view`: Snapshot with definitions, aliases and method lookup order.
    /// - `conditional`: Aliases with several possible destinations to compare across edits.
    ///
    /// Returns:
    /// Conditional alias destinations and indexed targets of generated and registered calls.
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

    /// Report changed registrations even when both endpoint bodies stayed the same.
    /// Add each changed endpoint to the set of targets for caller lookup.
    ///
    /// Args:
    /// - `old`: Earlier registrations and generated calls.
    /// - `bindings`: Rows to extend with old and new destinations, using null for absence.
    /// - `targets`: Candidate IDs to extend in place.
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

/// Constructor options which affect how arguments reach annotated fields.
pub(super) struct Dataclass {
    /// Whether the decorator can generate an initializer.
    pub init: bool,
    /// Whether fields default to requiring a named argument.
    pub keyword_only: bool,
    /// Whether no unknown option or second decorator can change the initializer.
    pub definite: bool,
}

/// Identify a standard dataclass decorator through imports in this view.
///
/// Args:
/// - `view`: Linked class and decorator definitions.
/// - `class`: Qualified class ID to inspect, without walking its bases.
///
/// Returns:
/// Options for a recognized dataclass, or None for an unrelated class.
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

/// Find the class supplying a generated constructor, including inherited ones.
/// A written initializer takes precedence over a generated one on a base.
///
/// Args:
/// - `view`: Linked definitions and class lookup order.
/// - `class`: Qualified ID of the class being constructed.
///
/// Returns:
/// The generating class and its options, or None for a custom or unknown initializer.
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
