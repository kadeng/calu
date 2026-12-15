//! Lightweight declared-type lookup. Keep an unknown alternative whenever
//! resolving a value needs flow analysis or a language-specific type checker.

use super::{File, View, bare, join, last, parent};
use crate::Unit;
use serde_json::{Value, json};

const UNKNOWN: &str = "?";
pub(super) const BUDGET: &str = "?budget";

/// Split a union or argument list without splitting a nested tuple or generic.
pub(super) fn parts(text: &str, separator: char) -> Vec<&str> {
    let mut nesting = 0_u32;
    let mut quoted = None;
    let mut start = 0;
    let mut out = vec![];
    for (i, c) in text.char_indices() {
        if let Some(q) = quoted {
            if c == q {
                quoted = None;
            }
            continue;
        }
        match c {
            '\'' | '"' => quoted = Some(c),
            '[' | '(' | '<' | '{' => nesting += 1,
            ']' | ')' | '>' | '}' => nesting = nesting.saturating_sub(1),
            c if c == separator && nesting == 0 => {
                out.push(text[start..i].trim());
                start = i + c.len_utf8();
            }
            _ => {}
        }
    }
    out.push(text[start..].trim());
    out
}

/// Split the final call or subscription. For example, make(key()).get(x)
/// splits after get, and make(key()) splits after make.
fn suffix(expr: &str, open: char, close: char) -> Option<(&str, &str)> {
    let base = expr.strip_suffix(close)?;
    let mut depth = 0;
    let mut quote = None;
    for (i, c) in base.char_indices().rev() {
        if let Some(q) = quote {
            if c == q {
                quote = None;
            }
        } else if matches!(c, '\'' | '"' | '\x60') {
            quote = Some(c);
        } else if c == close {
            depth += 1;
        } else if c == open {
            if depth == 0 {
                return Some((base[..i].trim(), base[i + 1..].trim()));
            }
            depth -= 1;
        }
    }
    None
}

fn ungroup(mut text: &str) -> &str {
    while text.starts_with('(')
        && let Some(("", inner)) = suffix(text, '(', ')')
    {
        text = inner;
    }
    text
}

pub(super) fn generic(ty: &str) -> Option<(&str, &str)> {
    suffix(ty, '[', ']').or_else(|| suffix(ty, '<', '>'))
}

/// Return the declared element or key at one projection, preserving nested types.
pub(super) fn element(ty: &str, index: Option<usize>, subscript: bool) -> Vec<String> {
    if let Some(item) = ty.strip_suffix("[]") {
        return vec![item.into()];
    }
    let Some((base, args)) = generic(ty) else {
        return unknown();
    };
    let items = parts(args, ',');
    let field = match last(base) {
        "tuple" | "Tuple" | "" if items.get(1) != Some(&"...") => {
            if let Some(i) = index {
                i
            } else {
                return items.into_iter().map(str::to_owned).collect();
            }
        }
        "dict" | "Dict" | "Mapping" | "MutableMapping" | "Map" | "Record" => usize::from(subscript),
        "list" | "List" | "Sequence" | "tuple" | "Tuple" | "Set" | "set" | "frozenset"
        | "Iterable" | "Iterator" | "Generator" | "AsyncIterator" | "AsyncIterable" | "Array"
        | "ReadonlyArray" | "Vec" | "Option" | "Result" => 0,
        _ => return unknown(),
    };
    items.get(field).map_or_else(unknown, |value| {
        parts(value, '|').into_iter().map(str::to_owned).collect()
    })
}

fn unknown() -> Vec<String> {
    vec![UNKNOWN.into()]
}

/// Additional evidence for impact or lint queries. Resolving hand-overs does
/// not require diagnostics, so we don't construct them during a project scan.
#[derive(Default)]
pub(super) struct Evidence {
    pub types: Vec<String>,
    pub claims: Vec<Value>,
    pub origins: Vec<Value>,
}

struct Lookup<'a> {
    view: &'a View,
    remaining: usize,
    evidence: Option<&'a mut Evidence>,
}

impl Lookup<'_> {
    fn origin(&mut self, file: &File, name: &str, reason: &str, offset: Option<u32>) {
        if let Some(info) = &mut self.evidence {
            let Some((path, _)) = self.view.defs.get(&file.module) else {
                return;
            };
            let item = json!({"path":path,"name":name,"cause":reason,"start":offset});
            if !info.origins.contains(&item) {
                info.origins.push(item);
            }
        }
    }

    /// An inherited method's annotation belongs to the defining file, even when
    /// the caller uses other names for those types.
    fn result(&mut self, id: &str, called: bool, depth: u8) -> Vec<String> {
        let Some((path, i)) = self.view.defs.get(id) else {
            return unknown();
        };
        let file = &self.view.files[path];
        let u = &file.facts.units[*i];
        if u.kind == "class" {
            return vec![id.into()];
        }
        if !called && u.kind != "get" {
            return unknown();
        }
        if !self.view.preserves_result(file, u) {
            self.origin(file, &u.name, "unrecognized decorator", Some(u.start));
            return unknown();
        }
        if u.returns.is_empty() && u.overloads.is_empty() {
            self.origin(file, &u.name, "missing return annotation", Some(u.start));
            return unknown();
        }
        let signatures = if u.overloads.is_empty() {
            std::slice::from_ref(u)
        } else {
            &u.overloads
        };
        let mut out = vec![];
        for signature in signatures {
            out.extend(self.annotation(file, &u.name, &signature.returns, depth + 1));
        }
        out
    }

    /// Follow copies and assignments. Keep unknown alternatives in unions.
    fn infer(&mut self, f: &File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        if depth > 24 || self.remaining == 0 {
            return vec![BUDGET.into()];
        }
        self.remaining -= 1;
        let text = ungroup(expr.trim()).trim_end_matches(['?', '!']);
        let e = text.strip_prefix("new ").unwrap_or(text).trim();
        if let Some(inner) = e.strip_prefix("await ") {
            return self
                .infer(f, scope, inner, depth + 1)
                .into_iter()
                .map(|ty| {
                    if let Some((base, arg)) = generic(&ty)
                        && matches!(last(base), "Promise" | "Awaitable" | "Coroutine")
                    {
                        return parts(arg, ',').last().unwrap_or(&UNKNOWN).to_string();
                    }
                    ty
                })
                .collect();
        }
        if e == "super()" || e == "super" {
            return self
                .view
                .bases
                .get(&join(&f.module, parent(scope)))
                .cloned()
                .unwrap_or_else(unknown);
        }
        if let Some((inner, index)) = e.rsplit_once('#')
            && let Ok(i) = index.parse::<usize>()
        {
            let mut out = vec![];
            for ty in self.infer(f, scope, inner, depth + 1) {
                if let Some(method) = self
                    .view
                    .member(&ty, "__iter__")
                    .or_else(|| self.view.member(&ty, "__aiter__"))
                {
                    for iter in self.result(&method, true, depth + 1) {
                        out.extend(element(&iter, None, false));
                    }
                } else {
                    out.extend(element(&ty, Some(i), false));
                }
            }
            return out;
        }
        if let Some((key, values)) = self.view.binding(f, scope, e) {
            if let Some(info) = &mut self.evidence
                && let Some(start) = f.facts.claims.get(key)
                && let Some((path, _)) = self.view.defs.get(&f.module)
            {
                let item = json!({"path":path,"start":start,"content_hash":f.hash,"name":key});
                if !info.claims.contains(&item) {
                    info.claims.push(item);
                }
            }
            let mut out = vec![];
            for value in values {
                if self.remaining == 0 {
                    out.push(BUDGET.into());
                    break;
                }
                if let Some(x) = value.strip_prefix('=') {
                    let (origin, expr) = x.split_once('\0').unwrap_or((parent(key), x));
                    out.extend(self.infer(f, origin, expr, depth + 1));
                } else {
                    if matches!(last(value), "Any" | "any" | "unknown" | "?") {
                        self.origin(f, key, "missing or imprecise annotation", None);
                    }
                    out.extend(self.annotation(f, parent(key), value, depth + 1));
                }
            }
            return out;
        }
        if let Some(("", values)) = suffix(e, '[', ']') {
            return parts(values, ',')
                .into_iter()
                .filter(|item| !item.is_empty())
                .flat_map(|item| self.infer(f, scope, item, depth + 1))
                .map(|item| format!("list[{item}]"))
                .collect();
        }
        if let Some((seq, index)) = suffix(e, '[', ']') {
            return self
                .infer(f, scope, seq, depth + 1)
                .iter()
                .flat_map(|t| element(t, index.parse().ok(), true))
                .collect();
        }
        let call = suffix(e, '(', ')');
        let name = call.map_or(e, |p| p.0).trim_end_matches(['?', '.']);
        let resolved = self.view.resolve(f, scope, name);
        if let Some((_, args)) = call
            && matches!(
                resolved.as_str(),
                "iter" | "aiter" | "builtins.iter" | "builtins.aiter"
            )
        {
            return self.infer(f, scope, parts(args, ',')[0], depth + 1);
        }
        if let Some((_, args)) = call
            && matches!(resolved.as_str(), "copy.copy" | "copy.deepcopy")
        {
            let method = if resolved == "copy.copy" {
                "__copy__"
            } else {
                "__deepcopy__"
            };
            let mut out = vec![];
            for ty in self.infer(f, scope, parts(args, ',')[0], depth + 1) {
                if let Some(id) = self.view.member(&ty, method)
                    && self.view.unit(&id).is_some_and(|u| !u.returns.is_empty())
                {
                    out.extend(self.result(&id, true, depth + 1));
                } else {
                    out.push(ty);
                }
            }
            return out;
        }
        if self.view.defs.contains_key(&resolved) {
            return self.result(&resolved, call.is_some(), depth);
        }
        if let Some((_, args)) = call
            && matches!(resolved.as_str(), "typing.cast" | "cast")
        {
            return self.annotation(f, scope, parts(args, ',')[0], depth + 1);
        }
        if call.is_some() && self.view.binding(f, scope, name).is_some() {
            let mut out = vec![];
            for k in self.infer(f, scope, name, depth + 1) {
                if let Some(method) = self.view.member(&k, "__call__") {
                    out.extend(self.result(&method, true, depth + 1));
                } else {
                    out.push(UNKNOWN.into());
                }
            }
            return out;
        }
        if let Some((recv, member)) = name.rsplit_once('.') {
            let m = member.trim();
            let mut out = vec![];
            for k in self.infer(f, scope, recv, depth + 1) {
                if k == BUDGET {
                    out.push(k);
                    continue;
                }
                if let Some(id) = self.view.member(&k, m) {
                    out.extend(self.result(&id, call.is_some(), depth));
                } else if let Some((base, args)) = generic(&k)
                    && call.is_some()
                    && matches!(last(base), "dict" | "Dict" | "Mapping" | "MutableMapping")
                {
                    let p = parts(args, ',');
                    let key = p.first().unwrap_or(&UNKNOWN);
                    let val = p.get(1).unwrap_or(&UNKNOWN);
                    out.push(match m {
                        "keys" => format!("Iterable[{key}]"),
                        "values" => format!("Iterable[{val}]"),
                        "items" => format!("Iterable[tuple[{key},{val}]]"),
                        "get" => val.to_string(),
                        _ => UNKNOWN.into(),
                    });
                } else {
                    let field = self.view.ancestors(&k).into_iter().find_map(|owner| {
                        let (path, i) = self.view.defs.get(&owner)?;
                        let file = &self.view.files[path];
                        let class = &file.facts.units[*i].name;
                        file.facts
                            .types
                            .contains_key(&join(class, m))
                            .then_some((file, class))
                    });
                    if let Some((file, class)) = field {
                        out.extend(self.infer(file, class, m, depth + 1));
                    } else {
                        out.push(UNKNOWN.into())
                    }
                }
            }
            return out;
        }
        if call.is_some() {
            self.origin(f, &resolved, "missing callable declaration", None);
        }
        unknown()
    }

    /// Qualify nested names in the declaration's own module before projecting
    /// elements in a caller. Do not substitute parameters of project generics.
    fn annotation(&mut self, f: &File, scope: &str, text: &str, depth: u8) -> Vec<String> {
        if depth > 24 || self.remaining == 0 {
            return vec![BUDGET.into()];
        }
        self.remaining -= 1;
        let ty = ungroup(text.trim().trim_matches(['\'', '"']));
        if ty.is_empty() || ty == UNKNOWN {
            return unknown();
        }
        if ty.contains('|') {
            let items = parts(ty, '|');
            if items.len() > 1 {
                return items
                    .iter()
                    .flat_map(|item| self.annotation(f, scope, item, depth + 1))
                    .collect();
            }
        }
        if let Some(class) = ty.strip_prefix("typeof ") {
            return vec![format!(
                "type[{}]",
                self.view.resolve(f, scope, class.trim())
            )];
        }
        if let Some(item) = ty.strip_suffix("[]") {
            return vec![format!(
                "Array[{}]",
                self.annotation(f, scope, item, depth + 1).join("|")
            )];
        }
        if let Some((base, args)) = generic(ty) {
            let name = self.view.resolve(f, scope, base);
            let items = parts(args, ',');
            match last(&name) {
                "Optional" | "Annotated" | "Final" | "ClassVar" | "Required" | "NotRequired" => {
                    return self.annotation(f, scope, items[0], depth + 1);
                }
                "Union" => {
                    return items
                        .iter()
                        .flat_map(|t| self.annotation(f, scope, t, depth + 1))
                        .collect();
                }
                "Callable" => return vec![name],
                _ if self.view.bases.contains_key(&name) => return vec![name],
                _ => {}
            }
            let args = items
                .iter()
                .map(|item| self.annotation(f, scope, item, depth + 1).join("|"))
                .collect::<Vec<_>>();
            return vec![format!("{name}[{}]", args.join(","))];
        }
        let mut at = scope;
        loop {
            if let Some(bound) = f.facts.type_bounds.get(&join(at, ty)) {
                return self.annotation(f, at, bound, depth + 1);
            }
            if at.is_empty() {
                break;
            }
            at = parent(at);
        }
        vec![self.view.resolve(f, scope, bare(ty))]
    }
}

impl View {
    /// Only keep a wrapped function's declared result when the decorator is
    /// known to preserve it or the callable input and output signatures agree.
    fn preserves_result(&self, f: &File, u: &Unit) -> bool {
        u.decorators.iter().all(|raw| {
            let name = self.resolve(f, parent(&u.name), raw);
            if matches!(
                name.as_str(),
                "property"
                    | "staticmethod"
                    | "classmethod"
                    | "typing.overload"
                    | "typing.override"
                    | "typing_extensions.override"
                    | "abc.abstractmethod"
                    | "functools.lru_cache"
                    | "functools.cache"
                    | "functools.cached_property"
            ) || matches!(last(raw), "setter" | "deleter" | "getter")
                || self.preserving_decorators.contains(&name)
            {
                return true;
            }
            self.unit(&name).is_some_and(|d| {
                d.params.first().is_some_and(|(_, ty)| {
                    *ty == d.returns
                        && (ty.contains("Callable")
                            || self.files[&self.defs[&name].0]
                                .facts
                                .type_bounds
                                .get(ty)
                                .is_some_and(|t| t.contains("Callable")))
                })
            })
        })
    }

    pub(super) fn declared(&self, f: &File, scope: &str, ty: &str) -> Vec<String> {
        Lookup {
            view: self,
            remaining: 128,
            evidence: None,
        }
        .annotation(f, scope, ty, 0)
    }

    pub(super) fn types(&self, f: &File, scope: &str, expr: &str) -> Vec<String> {
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            evidence: None,
        };
        lookup.infer(f, scope, expr, 0)
    }

    /// Collect the claim or missing declaration that a receiver answer depends on.
    pub(super) fn evidence(&self, f: &File, scope: &str, expr: &str) -> Evidence {
        let mut info = Evidence::default();
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            evidence: Some(&mut info),
        };
        info.types = lookup.infer(f, scope, expr, 0);
        info
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tuple_projections_do_not_flatten_nested_types() {
        assert_eq!(
            element("list[tuple[a.X,b.Y]]", Some(0), false),
            ["tuple[a.X,b.Y]"]
        );
        assert_eq!(
            element("dict[str,list[app.Item]]", None, true),
            ["list[app.Item]"]
        );
        assert_eq!(
            parts("A | Callable[[X | Y, Z], B]", '|'),
            ["A", "Callable[[X | Y, Z], B]"]
        );
    }
    #[test]
    fn nested_call_splits_at_outer_arguments() {
        assert_eq!(
            suffix("load(make()).fetch(key())", '(', ')'),
            Some(("load(make()).fetch", "key()"))
        );
    }
}
