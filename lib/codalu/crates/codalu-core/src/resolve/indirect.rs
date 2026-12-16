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
            for (local, export) in &file.facts.python_exports {
                let id = join(&file.module, local);
                let name = format!(
                    "{} {} {:?} {}",
                    export.library,
                    parent(&id),
                    export.operation,
                    export.name
                );
                result.bindings.entry(name).or_default().insert(id);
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
                    && let Some(definite) = generated_post_init(view, class)
                {
                    result
                        .bindings
                        .entry(format!("{class}().__post_init__"))
                        .or_default()
                        .insert(target.clone());
                    result
                        .hooks
                        .insert(class.clone(), Hook { target, definite });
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

/// Check whether the effective initializer could call the class's post-init hook.
/// A generated initializer can be inherited. It only calls the hook if the hook
/// existed when that initializer was generated. An explicit initializer owns
/// its calls and must be searched in its own body.
///
/// Args:
/// - `view`: Linked class and decorator definitions.
/// - `class`: Constructed class with an indexed post-init method.
///
/// Returns:
/// Some(true) for a known generated call, Some(false) for a possible one,
/// or None when no such call is evident.
fn generated_post_init(view: &View, class: &str) -> Option<bool> {
    for base in view.ancestors(class) {
        if view.defs.contains_key(&join(&base, "__init__")) {
            return None;
        }
        let Some((path, index)) = view.defs.get(&base) else {
            continue;
        };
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
            if init == Some("False") {
                continue;
            }
            view.member(&base, "__post_init__")?;
            let definite = matches!(init, None | Some("True"))
                && !options.is_some_and(|k| k.contains_key(""))
                && unit.decorators.len() == 1;
            return Some(definite);
        }
    }
    None
}
