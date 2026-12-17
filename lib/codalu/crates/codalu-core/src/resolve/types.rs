//! Lightweight flow-insensitive type inference from annotations and simple expressions.
//!
//! Follows assignments and calls across scopes and files without simulating control flow
//! or selecting among overloads: if `writer` is assigned two types in different branches,
//! both candidates are returned for `writer.save()`. `"?"` marks missing type information;
//! `"?budget"` marks a chain cut short by the visit or depth limit.
//!
//! Budget and evidence:
//! - Every top-level lookup shares 128 expression/annotation visits across all branches
//!   and caps recursion at depth 24.
//! - Plain lookups (`types`, `types_cached`, `declared`) compute only candidate type strings;
//!   `View::evidence` (used by `impact`, `lint`, and `duck_types`) also records explicit
//!   type claims and upstream diagnostic origins (missing/imprecise annotations, unknown
//!   decorators, missing callables, and recursive assignments).

use super::{File, View, bare, join, last, parent};
use crate::Unit;
use serde_json::{Value, json};
use std::collections::HashMap;

/// Per-file memoization cache for repeated expression type lookups within a single
/// `impact` or `scan_file_transfers` pass.
///
/// Keys identify files by `&File` pointer address, so a `QueryCache` must not outlive
/// the `&View` borrow for which it was populated.
#[derive(Default)]
pub(super) struct QueryCache {
    /// Cached `(file_ptr, scope, expression)` to resolved candidate types.
    types: HashMap<(usize, String, String), Vec<String>>,
}

/// Unknown type, kept alongside any known alternatives.
const UNKNOWN: &str = "?";
/// Unknown type caused by the local depth or visit limit.
pub(super) const BUDGET: &str = "?budget";

/// Split a delimited type or argument list outside balanced `[]`, `()`, `<>`, `{}` groups
/// and simple `'...'` / `"..."` quotes (backticks and backslash escapes are not handled).
///
/// Args:
/// - `text`: Written union, generic argument list, or call argument list.
/// - `separator`: Top-level delimiter character (typically `','` or `'|'`).
///
/// Returns:
/// Trimmed pieces in order, including empty ones. Empty input returns `[""]`.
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

/// Split a trailing balanced delimiter group off an expression (scanning right-to-left
/// while skipping `'...'`, `"..."`, and `` `...` `` quotes, without escape handling).
/// For example, `load().get(key())` with `('(', ')')` splits into `("load().get", "key()")`.
///
/// Args:
/// - `expr`: Expression to split, expected to end with `close`.
/// - `open`: Opening delimiter character.
/// - `close`: Matching closing delimiter character.
///
/// Returns:
/// `Some((trimmed_prefix, trimmed_inner))`, or `None` if `expr` lacks a matching trailing pair.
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

/// Remove grouping parentheses that enclose the entire expression.
///
/// Args:
/// - `text`: Candidate expression, possibly enclosed repeatedly.
///
/// Returns:
/// Innermost expression with any partial groups preserved.
fn ungroup(mut text: &str) -> &str {
    while text.starts_with('(')
        && let Some(("", inner)) = suffix(text, '(', ')')
    {
        text = inner;
    }
    text
}

/// Recognize both bracket and angle forms of generic type application.
///
/// Args:
/// - `ty`: Written type, such as `List[T]` or `Array<T>`.
///
/// Returns:
/// Base and argument text without delimiters, or `None` for a bare type.
pub(super) fn generic(ty: &str) -> Option<(&str, &str)> {
    suffix(ty, '[', ']').or_else(|| suffix(ty, '<', '>'))
}

/// Project the element type obtained by one step of iteration, destructuring, or indexing.
///
/// Supports `T[]` arrays, fixed tuples (selecting `index` or all positions when `None`),
/// variadic tuples (`tuple[T, ...]`), mappings (`dict`/`Mapping`/`Map`/`Record`, selecting
/// key at 0 when `!subscript` and value at 1 when `subscript`), and single-element
/// containers (`list`, `Sequence`, `Set`, `Iterable`/`Iterator`/`Generator`, `Async*`,
/// `Array`/`ReadonlyArray`, `Vec`, `Option`, `Result` — all selecting type argument 0).
/// Splits the selected type argument on `|`.
///
/// Args:
/// - `ty`: Container type with already-resolved type arguments.
/// - `index`: Fixed tuple position, or `None` to return every element position.
/// - `subscript`: For mappings, `true` selects the value type and `false` selects the key type.
///
/// Returns:
/// Candidate element types, or `["?"]` for unsupported containers or out-of-range positions.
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
        | "Iterable" | "Iterator" | "Generator" | "AsyncIterator" | "AsyncIterable"
        | "AsyncGenerator" | "Array" | "ReadonlyArray" | "Vec" | "Option" | "Result" => 0,
        _ => return unknown(),
    };
    items.get(field).map_or_else(unknown, |value| {
        parts(value, '|').into_iter().map(str::to_owned).collect()
    })
}

/// Preserve a branch whose type is unavailable during a union lookup.
///
/// Returns:
/// A single unknown candidate.
fn unknown() -> Vec<String> {
    vec![UNKNOWN.into()]
}

/// What receiver lookup found and where its assumptions came from.
/// The same claim or missing declaration appears once per expression.
#[derive(Default)]
pub(super) struct Evidence {
    /// Candidate receiver types, possibly including unknowns and duplicates.
    pub types: Vec<String>,
    /// Explicit type claims with the source hash and byte offset used for lookup.
    pub claims: Vec<Value>,
    /// Missing or imprecise declarations, with a byte offset when available.
    pub origins: Vec<Value>,
}

/// Mutable state for one bounded type-lookup traversal, shared across recursive calls
/// (including cross-file lookups).
struct Lookup<'a> {
    /// Snapshot supplying definitions, hierarchies, and file facts.
    view: &'a View,
    /// Remaining expression/annotation visit budget (starts at 128).
    remaining: usize,
    /// Stack of currently active binding keys (by pointer identity in `Facts::types`)
    /// to break self-referential assignments like `rest = rest.strip()`.
    active: Vec<&'a String>,
    /// Set to `true` whenever a lookup in the current subtree hits a cycle in `active`,
    /// preventing path-dependent partial results from being written to `cache`.
    cycled: bool,
    /// Optional sink collecting explicit type claims and diagnostic origins.
    evidence: Option<&'a mut Evidence>,
    /// Optional per-file memoization cache shared across queries.
    cache: Option<&'a mut QueryCache>,
}

impl<'a> Lookup<'a> {
    /// Keep a distinct explanation for an uncertain lookup when tracing is enabled.
    /// Skip files without an indexed module.
    ///
    /// Args:
    /// - `file`: File where the information was lost.
    /// - `name`: Variable or declaration that caused the uncertainty.
    /// - `reason`: Explanation shown to the reviewer.
    /// - `offset`: Start byte in the decoded file when available.
    fn origin(&mut self, file: &File, name: &str, reason: &str, offset: Option<u32>) {
        if let Some(info) = &mut self.evidence {
            let Some((path, _)) = self.view.defs.get(&file.module) else {
                return;
            };
            let item = json!({"path":path,"content_hash":file.hash,"name":name,"cause":reason,"start":offset});
            if !info.origins.contains(&item) {
                info.origins.push(item);
            }
        }
    }

    /// Resolve the type produced by referencing or calling an indexed declaration `id`.
    ///
    /// Classes return `[id]` even when `!called` (allowing `cls = MyClass` aliases to stay
    /// visible); other non-getter units return `["?"]` when `!called` because referencing a
    /// function does not invoke it. Recognizes single-decorator `@contextlib.contextmanager`
    /// and `@contextlib.asynccontextmanager` (wrapping the yielded type in `ContextManager`).
    /// When `u.overloads` is non-empty, resolves return types from the overload signatures
    /// rather than the implementation header. Records origins for unrecognized decorators,
    /// missing return annotations, and imprecise (`Any`/`any`/`unknown`) returns.
    ///
    /// Args:
    /// - `id`: Qualified declaration ID.
    /// - `called`: True when the expression invokes `id` (e.g. `f()`), false for a bare read.
    /// - `depth`: Current recursion depth in this lookup.
    ///
    /// Returns:
    /// Qualified candidate result types, or `["?"]` when absent or blocked by an unknown decorator.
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
        if let [decorator] = u.decorators.as_slice() {
            let id = self.view.resolve(file, parent(&u.name), decorator);
            let context = match self.view.library_name(&id) {
                Some("contextlib.contextmanager") => Some("typing.ContextManager"),
                Some("contextlib.asynccontextmanager") => Some("typing.AsyncContextManager"),
                _ => None,
            };
            if let Some(manager) = context {
                return self
                    .annotation(file, &u.name, &u.returns, depth + 1)
                    .iter()
                    .flat_map(|ty| element(ty, None, false))
                    .map(|item| format!("{manager}[{item}]"))
                    .collect();
            }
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
            if matches!(last(&signature.returns), "Any" | "any" | "unknown") {
                self.origin(
                    file,
                    &u.name,
                    "imprecise return annotation",
                    Some(signature.start),
                );
            }
            out.extend(self.annotation(file, &u.name, &signature.returns, depth + 1));
        }
        out
    }

    /// Estimate candidate types for `expr`, consulting and updating `self.cache` when safe.
    ///
    /// Enforces the depth-24 and 128-visit limits (returning `["?budget"]` when exhausted)
    /// and delegates uncached work to [`Lookup::infer_uncached`].
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local lexical scope for unqualified names.
    /// - `expr`: Source or adapter-normalized expression (`items#0`, `items#iter`, `items#aiter`).
    /// - `depth`: Current recursion depth, starting at 0.
    ///
    /// Returns:
    /// Candidate types, possibly including `"?"` or `"?budget"`. An empty list literal yields `[]`.
    fn infer(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        if depth > 24 || self.remaining == 0 {
            return vec![BUDGET.into()];
        }
        let cache_key = self.cache.is_some().then(|| {
            (
                std::ptr::from_ref(f) as usize,
                scope.to_owned(),
                expr.to_owned(),
            )
        });
        if let (Some(key), Some(cache)) = (&cache_key, &self.cache)
            && let Some(hit) = cache.types.get(key)
        {
            return hit.clone();
        }
        let prev_cycled = self.cycled;
        self.cycled = false;
        let result = self.infer_uncached(f, scope, expr, depth);
        let hit_cycle = self.cycled;
        self.cycled |= prev_cycled;
        // Skip caching when:
        // 1. A cycle was hit: the result depended on which bindings were already on `active`,
        //    so another entry point could legitimately resolve this expression further.
        // 2. A nested call (`depth > 0`) hit `?budget`: it may have only run out because the
        //    outer query already spent most of the 128-visit budget; caching `?budget` would
        //    poison later top-level lookups that start with a fresh budget.
        if let (Some(key), Some(cache)) = (cache_key, &mut self.cache)
            && !hit_cycle
            && (depth == 0 || !result.iter().any(|t| t == BUDGET))
        {
            cache.types.insert(key, result.clone());
        }
        result
    }

    /// Perform one uncached step of expression type inference, consuming one visit from
    /// `self.remaining`.
    ///
    /// Handles `await` unwrapping (`Promise`/`Awaitable`/`Coroutine` last type arg), `super`,
    /// adapter projection suffixes (`#0`, `#iter`, `#aiter`), local bindings (with cycle
    /// detection, type-claim recording, and `=` deferred expressions in their original scope),
    /// list literals, subscripts, stdlib special forms (`iter`/`aiter`, `contextlib.closing`/
    /// `aclosing`, `copy.copy`/`deepcopy`, `typing.cast`), direct definitions, imported module
    /// globals/class attributes, `__call__` on local callables, and dotted member/field lookup
    /// (with `typing.Self`, `ContextManager.__enter__`, `dict` views, and caller-scope
    /// `type_bounds` substitution). Records `"missing callable declaration"` for unresolved calls.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local lexical scope for unqualified names.
    /// - `expr`: Source or adapter-normalized expression.
    /// - `depth`: Current recursion depth, starting at 0.
    ///
    /// Returns:
    /// Candidate types, possibly including `"?"` or `"?budget"`. An empty list literal yields `[]`.
    fn infer_uncached(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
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
            && (index.parse::<usize>().is_ok() || matches!(index, "iter" | "aiter"))
        {
            let operation = if index == "aiter" {
                "__aiter__"
            } else {
                "__iter__"
            };
            let position = index.parse().ok();
            let mut out = vec![];
            for ty in self.infer(f, scope, inner, depth + 1) {
                if let Some(method) = self.view.member(&ty, operation) {
                    for iter in self.result(&method, true, depth + 1) {
                        out.extend(element(&iter, None, false));
                    }
                } else {
                    out.extend(element(&ty, position, false));
                }
            }
            return out;
        }
        if let Some((key, values)) = self.view.binding(f, scope, e) {
            if self.active.iter().any(|&k| std::ptr::eq(k, key)) {
                self.cycled = true;
                self.origin(f, key, "recursive value assignment", None);
                return unknown();
            }
            self.active.push(key);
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
            self.active.pop();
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
        let resolved = if call.is_some() {
            self.view.callee(f, scope, name)
        } else {
            self.view.resolve(f, scope, name)
        };
        if let Some((_, args)) = call
            && matches!(
                resolved.as_str(),
                "iter" | "aiter" | "builtins.iter" | "builtins.aiter"
            )
        {
            return self.infer(f, scope, parts(args, ',')[0], depth + 1);
        }
        if let Some((_, args)) = call
            && let Some(closing @ ("contextlib.closing" | "contextlib.aclosing")) =
                self.view.library_name(&resolved)
        {
            let manager = if closing == "contextlib.closing" {
                "typing.ContextManager"
            } else {
                "typing.AsyncContextManager"
            };
            return self
                .infer(f, scope, parts(args, ',')[0], depth + 1)
                .into_iter()
                .map(|ty| format!("{manager}[{ty}]"))
                .collect();
        }
        if let Some((_, args)) = call
            && let Some(copy) = self.view.library_name(&resolved)
            && matches!(copy, "copy.copy" | "copy.deepcopy")
        {
            let method = if copy == "copy.copy" {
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
        // Resolve an imported module global or class attribute (e.g. `from app.ui import console`).
        if let Some((path, i)) = self.view.defs.get(parent(&resolved)) {
            let declaring = &self.view.files[path];
            let decl_scope = &declaring.facts.units[*i].name;
            let var_name = last(&resolved);
            let var_key = join(decl_scope, var_name);
            if declaring.facts.types.contains_key(&var_key) {
                let candidate_types = self.infer(declaring, decl_scope, var_name, depth + 1);
                if call.is_none() {
                    return candidate_types;
                }
                let mut out = vec![];
                for k in candidate_types {
                    if let Some(method) = self.view.member(&k, "__call__") {
                        out.extend(self.result(&method, true, depth + 1));
                    } else {
                        out.push(UNKNOWN.into());
                    }
                }
                return out;
            }
        }
        if let Some((_, args)) = call
            && matches!(
                self.view.library_name(&resolved),
                Some("typing.cast" | "cast")
            )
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
                    for ty in self.result(&id, call.is_some(), depth) {
                        out.push(
                            if matches!(ty.as_str(), "typing.Self" | "typing_extensions.Self") {
                                k.clone()
                            } else {
                                ty
                            },
                        );
                    }
                } else if call.is_some()
                    && let Some((base, args)) = generic(&k)
                    && matches!(
                        (self.view.library_name(base), m),
                        (
                            Some("typing.ContextManager" | "contextlib.AbstractContextManager"),
                            "__enter__"
                        ) | (
                            Some(
                                "typing.AsyncContextManager"
                                    | "contextlib.AbstractAsyncContextManager"
                            ),
                            "__aenter__"
                        )
                    )
                {
                    out.extend(
                        parts(parts(args, ',')[0], '|')
                            .into_iter()
                            .map(str::to_owned),
                    );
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
                    let field = self.view.ancestors(&k).iter().find_map(|owner| {
                        let (path, i) = self.view.defs.get(owner)?;
                        let file = &self.view.files[path];
                        let class = &file.facts.units[*i].name;
                        file.facts
                            .types
                            .contains_key(&join(class, m))
                            .then_some((file, class))
                    });
                    if let Some((file, class)) = field {
                        for ty in self.infer(file, class, m, depth + 1) {
                            if !self.view.defs.contains_key(&ty)
                                && f.facts.type_bounds.contains_key(&join(scope, last(&ty)))
                            {
                                out.extend(self.annotation(f, scope, last(&ty), depth + 1));
                            } else {
                                out.push(ty);
                            }
                        }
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

    /// Resolve a written type annotation in its declaring scope, consuming one budget visit.
    ///
    /// Expands `|` and `Union[...]` into separate candidates, unwraps single-argument
    /// wrappers (`Optional`, `Annotated`, `Final`, `ClassVar`, `Required`, `NotRequired` —
    /// dropping `None` from `Optional[T]` since `dispatch` rules out `None` anyway), maps
    /// `typeof X` to `type[X]` and `T[]` to `Array[T]`, drops type arguments on `Callable`
    /// and indexed classes in `View::bases` (keeping only the base name), preserves arguments
    /// on standard collections/managers, and expands local `type_bounds` and cross-file
    /// `type_aliases`.
    ///
    /// Args:
    /// - `f`: File containing the annotation.
    /// - `scope`: File-local scope of the annotated declaration.
    /// - `text`: Written or adapter-normalized type spelling.
    /// - `depth`: Current recursion depth within this lookup.
    ///
    /// Returns:
    /// Qualified candidate types, union arms, or uncertainty markers (`"?"`, `"?budget"`).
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
        let resolved = self.view.resolve(f, scope, bare(ty));
        if let Some((path, i)) = self.view.defs.get(parent(&resolved)) {
            let declaring = &self.view.files[path];
            let scope = &declaring.facts.units[*i].name;
            let key = join(scope, last(&resolved));
            if let Some(value) = declaring.facts.type_aliases.get(&key) {
                return self.annotation(declaring, scope, value, depth + 1);
            }
        }
        vec![resolved]
    }
}

impl View {
    /// Check whether every decorator on `u` is trusted to preserve its declared return type.
    ///
    /// Accepts built-in/stdlib non-transforming decorators (`property`, `staticmethod`,
    /// `classmethod`, `overload`, `override`, `abstractmethod`, `lru_cache`, `cache`,
    /// `cached_property`, `.setter`/`.deleter`/`.getter`), user-configured
    /// `View::preserving_decorators`, and indexed project decorators whose first parameter
    /// annotation string equals their return annotation string and names `Callable` (or a
    /// module-level `TypeVar` bounded by a `Callable` type).
    ///
    /// Args:
    /// - `f`: File defining the decorated declaration.
    /// - `u`: Unit carrying written decorator spellings.
    ///
    /// Returns:
    /// True when every decorator on `u` is trusted to leave `u.returns` valid.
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

    /// Resolve a standalone annotation with a fresh budget and no diagnostics.
    ///
    /// Args:
    /// - `f`: Declaring file.
    /// - `scope`: Starting lexical scope.
    /// - `ty`: Type spelling to qualify.
    ///
    /// Returns:
    /// Candidate names and any uncertainty markers.
    pub(super) fn declared(&self, f: &File, scope: &str, ty: &str) -> Vec<String> {
        Lookup {
            view: self,
            remaining: 128,
            active: Vec::new(),
            cycled: false,
            evidence: None,
            cache: None,
        }
        .annotation(f, scope, ty, 0)
    }

    /// Find types for a use when the caller doesn't need diagnostic locations.
    ///
    /// Args:
    /// - `f`: File containing the use.
    /// - `scope`: Local scope where lookup starts.
    /// - `expr`: Expression or deferred value spelling.
    ///
    /// Returns:
    /// Possible receiver types from a fresh lookup budget.
    pub(super) fn types(&self, f: &File, scope: &str, expr: &str) -> Vec<String> {
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            active: Vec::new(),
            cycled: false,
            evidence: None,
            cache: None,
        };
        lookup.infer(f, scope, expr, 0)
    }

    /// Find types for a use, reusing any earlier answer from this query's cache
    /// at every recursive step.
    ///
    /// Args:
    /// - `cache`: Per-query memoization table.
    /// - `f`: File containing the use.
    /// - `scope`: Local scope where lookup starts.
    /// - `expr`: Expression or deferred value spelling.
    ///
    /// Returns:
    /// Possible receiver types from cache or a fresh lookup budget.
    pub(super) fn types_cached(
        &self,
        cache: &mut QueryCache,
        f: &File,
        scope: &str,
        expr: &str,
    ) -> Vec<String> {
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            active: Vec::new(),
            cycled: false,
            evidence: None,
            cache: Some(cache),
        };
        lookup.infer(f, scope, expr, 0)
    }

    /// Explain which declarations and assumptions support a receiver answer.
    ///
    /// Args:
    /// - `f`: File containing the use.
    /// - `scope`: Local scope where lookup starts.
    /// - `expr`: Expression to trace back to declarations.
    ///
    /// Returns:
    /// The candidates from `types` plus recorded type claims and sources of uncertainty.
    pub(super) fn evidence(&self, f: &File, scope: &str, expr: &str) -> Evidence {
        let mut info = Evidence::default();
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            active: Vec::new(),
            cycled: false,
            evidence: Some(&mut info),
            cache: None,
        };
        info.types = lookup.infer(f, scope, expr, 0);
        info
    }
}

/// Check expression parsing and type projections without reading a checkout.
#[cfg(test)]
mod tests {
    use super::*;
    /// Check in memory that one projection preserves a nested tuple or list
    /// and a union split leaves a callable's own argument types intact.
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
    /// Check that nested calls in both the receiver and arguments survive a suffix split.
    #[test]
    fn nested_call_splits_at_outer_arguments() {
        assert_eq!(
            suffix("load(make()).fetch(key())", '(', ')'),
            Some(("load(make()).fetch", "key()"))
        );
    }
}
