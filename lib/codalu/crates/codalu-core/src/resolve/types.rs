//! Lightweight flow-insensitive type inference from annotations and simple expressions.
//!
//! Follows assignments and calls across scopes and files without simulating control flow
//! or selecting among overloads: if `writer` is assigned two types in different branches,
//! both candidates are returned for `writer.save()`. `"?"` marks missing type information;
//! `"?budget"` marks a chain cut short by the visit or depth limit.
//!
//! Budget and evidence:
//! - Every top-level lookup shares 128 expression/annotation visits (256 in
//!   `View::found_cached`) across all branches and caps recursion at depth 24.
//! - Plain lookups (`types`, `types_cached`, `declared`) compute only candidate type strings;
//!   `View::evidence` (used by `impact`, `lint`, and `duck_types`) also records explicit
//!   type claims and upstream diagnostic origins (missing/imprecise annotations, unknown
//!   decorators, missing callables, and recursive assignments).

use super::{File, Site, SiteKind, View, bare, calls, join, last, parent};
use crate::Unit;
use serde_json::{Value, json};
use std::collections::HashMap;

pub(super) mod scoping;

/// Per-file memoization cache for repeated expression type lookups within a single
/// `impact` or `scan_file_transfers` pass.
///
/// Keys identify files by `&File` pointer address, so a `QueryCache` must not outlive
/// the `&View` borrow for which it was populated.
#[derive(Default)]
pub(super) struct QueryCache {
    /// Cached `(file_ptr, scope, expression)` to resolved candidate types.
    types: HashMap<(usize, String, String), Vec<String>>,
    /// Cached `(file_ptr, scope)` of a function literal to the types of its `this`, and whether
    /// it may have none of its own ([`Lookup::literal_this`]).
    receivers: HashMap<(usize, String), (Vec<String>, bool)>,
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

/// Check that [`parts`] finds exactly the items of a parenthesized Python expression.
///
/// `parts` doesn't parse Python. It takes comparisons for brackets, doesn't know comments,
/// escapes, triple quotes and quotes inside an f-string, and splits at the commas of a
/// lambda, a generator or a `yield`. A wrong split moves every later item to another
/// position. So this function refuses each text in which one of these could occur.
///
/// Args:
/// - `inner`: Source text between the parentheses.
///
/// Returns:
/// True when each top-level comma in `inner` separates two tuple items. False also for many
/// tuples that `parts` splits correctly, such as one with a dict literal.
fn splits_exactly(inner: &str) -> bool {
    !inner.contains(['<', '>', '#', '\\', '{'])
        && !inner.contains("\"\"\"")
        && !inner.contains("'''")
        && !inner
            .split(|c: char| !(c.is_alphanumeric() || c == '_'))
            .any(|word| matches!(word, "lambda" | "for" | "yield"))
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
pub(super) fn suffix(expr: &str, open: char, close: char) -> Option<(&str, &str)> {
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
/// Tuple literals (containing a top-level `,`) are preserved so they are not misread
/// as a single parenthesized expression.
///
/// Args:
/// - `text`: Candidate expression, possibly enclosed repeatedly.
///
/// Returns:
/// Innermost expression with any partial groups or tuple literals preserved.
fn ungroup(mut text: &str) -> &str {
    while text.starts_with('(')
        && let Some(("", inner)) = suffix(text, '(', ')')
        && parts(inner, ',').len() == 1
    {
        text = inner;
    }
    text
}

/// Find the rightmost `.` at nesting depth 0 outside quotes and `()`/`[]`/`{}` groups.
///
/// Prevents dots inside string literals, dict/tuple literals, or callback bodies from
/// splitting a non-member expression into spurious recursive lookups.
///
/// Args:
/// - `expr`: Candidate expression text.
///
/// Returns:
/// `Some((left, right))` around the rightmost outer `.`, or `None` if none exists.
fn rfind_outer_dot(expr: &str) -> Option<(&str, &str)> {
    let mut depth = 0_u32;
    let mut quote = None;
    for (i, c) in expr.char_indices().rev() {
        if let Some(q) = quote {
            if c == q {
                quote = None;
            }
            continue;
        }
        match c {
            '\'' | '"' | '\x60' => quote = Some(c),
            ')' | ']' | '}' => depth += 1,
            '(' | '[' | '{' => depth = depth.saturating_sub(1),
            '.' if depth == 0 => return Some((&expr[..i], &expr[i + 1..])),
            _ => {}
        }
    }
    None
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

/// Recognize the resolved name of Python's library type for callables.
///
/// Args:
/// - `name`: Resolved type name, without type arguments.
///
/// Returns:
/// True for `typing.Callable`, `collections.abc.Callable` and
/// `typing_extensions.Callable`. A project type of the same short name is not one.
pub(super) fn is_library_callable(name: &str) -> bool {
    matches!(
        name,
        "typing.Callable" | "collections.abc.Callable" | "typing_extensions.Callable"
    )
}

/// Say whether a resolved Python type is `None` or one of the built-in types.
///
/// Args:
/// - `ty`: Resolved type spelling, possibly with arguments.
///
/// Returns:
/// True for `None`, `NoneType` and every type `python_builtin` accepts. An instance of
/// an ordinary project class is none of these.
pub(super) fn is_none_or_builtin(ty: &str) -> bool {
    matches!(ty, "None" | "NoneType") || super::python_builtin(ty)
}

/// Read the return type that `annotation` kept on a Python library `Callable`.
///
/// Args:
/// - `ty`: Resolved type, as `annotation` returns it.
///
/// Returns:
/// The arms of the return type for a type such as `typing.Callable[str|None]` or
/// `typing.Callable[app.Shape]`. `annotation` produces this form only when every arm
/// is `None`, a built-in type or a class Codalu has read. `None` for a `Callable`
/// without a kept return type and for every other type. The caller decides what the
/// arms prove (`View::callable_cannot_construct`).
pub(super) fn kept_callable_return(ty: &str) -> Option<Vec<&str>> {
    let (base, args) = suffix(ty, '[', ']')?;
    let arms = parts(args, '|');
    (is_library_callable(base) && !arms.is_empty()).then_some(arms)
}

/// Check that every bracket of a resolved type has its partner.
///
/// Only then does [`parts`] find the true borders between type arguments. The arrow of a
/// function type and the text of a `Literal` can contain a bracket that is no delimiter.
///
/// Args:
/// - `ty`: Resolved type or type argument list.
///
/// Returns:
/// True when all brackets are paired and properly nested and `ty` has no quote.
fn balanced(ty: &str) -> bool {
    let mut open = vec![];
    for c in ty.chars() {
        match c {
            '[' => open.push(']'),
            '(' => open.push(')'),
            '<' => open.push('>'),
            '{' => open.push('}'),
            ']' | ')' | '>' | '}' if open.pop() != Some(c) => return false,
            '\'' | '"' => return false,
            _ => {}
        }
    }
    open.is_empty()
}

/// Read the slots of a tuple type with a fixed length.
///
/// Args:
/// - `ty`: Type with already-resolved type arguments.
///
/// Returns:
/// The slot types in order, unions unsplit. `None` for `tuple[T, ...]`, the empty tuple,
/// every other type, and a tuple whose slot borders are not certain (see [`balanced`]).
pub(super) fn fixed_tuple(ty: &str) -> Option<Vec<&str>> {
    let (base, args) = generic(ty)?;
    let items = parts(args, ',');
    (matches!(last(base), "tuple" | "Tuple" | "")
        && !args.is_empty()
        && balanced(args)
        && items.get(1) != Some(&"..."))
    .then_some(items)
}

/// Project the element type obtained by one step of iteration, destructuring, or indexing.
///
/// Supports `T[]` arrays, fixed tuples (selecting `index` or all positions when `None`),
/// variadic tuples (`tuple[T, ...]`), mappings (`dict`/`Mapping`/`Map`/`Record`, selecting
/// key at 0 when `!subscript` and value at 1 when `subscript`), and single-element
/// containers (`list`, `Sequence`, `Set`, `Iterable`/`Iterator`/`Generator`, `Async*`,
/// `Array`/`ReadonlyArray`, `Vec`, `Option` — all selecting type argument 0). `Result`
/// selects type argument `index`, or 0 when `index` is `None`. Splits every selected type
/// argument on `|`, also each position of a fixed tuple. Only the item of `T[]` is returned
/// as written, unions included.
///
/// Args:
/// - `ty`: Container type with already-resolved type arguments, or `"?budget"`.
/// - `index`: Position in a fixed tuple or type argument of `Result`. `None` returns every
///   tuple position. Other containers ignore it.
/// - `subscript`: For mappings, `true` selects the value type and `false` selects the key type.
///
/// Returns:
/// Candidate element types, or `["?"]` for unsupported containers or out-of-range positions.
/// `"?budget"` stays `"?budget"`, so that a reader still sees why the type is unknown.
pub(super) fn element(ty: &str, index: Option<usize>, subscript: bool) -> Vec<String> {
    if ty == BUDGET {
        return vec![ty.into()];
    }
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
                return items
                    .iter()
                    .flat_map(|item| parts(item, '|'))
                    .map(str::to_owned)
                    .collect();
            }
        }
        "dict" | "Dict" | "Mapping" | "MutableMapping" | "Map" | "ReadonlyMap" | "Record"
        | "defaultdict" | "OrderedDict" => usize::from(subscript),
        "list" | "List" | "Sequence" | "MutableSequence" | "Collection" | "deque" | "tuple"
        | "Tuple" | "Set" | "set" | "frozenset" | "FrozenSet" | "ReadonlySet" | "Iterable"
        | "Iterator" | "Generator" | "AsyncIterator" | "AsyncIterable" | "AsyncGenerator"
        | "Array" | "ReadonlyArray" | "Vec" | "Option" => 0,
        "Result" => index.unwrap_or(0),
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

/// Check whether a single scalar type spelling represents an unknown or top type.
///
/// Args:
/// - `ty`: Resolved scalar type spelling without top-level `|` unions.
///
/// Returns:
/// True for unknown markers (`?`, `?budget`) and Python/TypeScript top types (`Any`, `any`, `unknown`, `object`).
pub(super) fn is_top_scalar(ty: &str) -> bool {
    matches!(
        ty,
        UNKNOWN
            | BUDGET
            | "Any"
            | "typing.Any"
            | "typing_extensions.Any"
            | "any"
            | "unknown"
            | "object"
            | "builtins.object"
    )
}

/// Check whether a resolved type or any nested union arm or container element is an unknown or top type.
///
/// Args:
/// - `ty`: Resolved type spelling.
///
/// Returns:
/// True when `ty`, any arm of its unions, or any generic element type is unknown or top-typed.
pub(super) fn contains_top_type(ty: &str) -> bool {
    if ty.contains('|') {
        let items = parts(ty, '|');
        if items.len() > 1 {
            return items.into_iter().any(contains_top_type);
        }
    }
    if is_top_scalar(ty) {
        return true;
    }
    if let Some(inner) = ty.strip_suffix("[]") {
        return !inner.is_empty() && inner != "tuple" && contains_top_type(inner);
    }
    if let Some((_, args)) = generic(ty) {
        return parts(args, ',').into_iter().any(contains_top_type);
    }
    false
}

/// Strip synthetic local-scope markers (`<local@LABEL>`) from recorded origin names so
/// user-facing diagnostics and `duck_types` reports name enclosing functions cleanly.
///
/// Args:
/// - `name`: Raw scope-qualified symbol or variable name.
///
/// Returns:
/// Origin name with `<local@LABEL>` segments removed.
fn clean_origin_name(name: &str) -> String {
    if !name.contains("<local@") {
        return name.to_owned();
    }
    let cleaned = name
        .split('.')
        .filter(|seg| !(seg.starts_with("<local@") && seg.ends_with('>')))
        .collect::<Vec<_>>()
        .join(".");
    if cleaned.is_empty() {
        name.to_owned()
    } else {
        cleaned
    }
}

/// Substitute `Self` references (`typing.Self`, `typing_extensions.Self`, or bare `Self`)
/// inside a resolved return or container type with `class_id`.
///
/// Args:
/// - `ty`: Resolved type string, possibly containing `Self` inside generics or unions.
/// - `class_id`: Concrete or declaring receiver class ID to substitute.
///
/// Returns:
/// Updated type string with `Self` replaced by `class_id`.
fn substitute_self(ty: &str, class_id: &str) -> String {
    if matches!(ty, "typing.Self" | "typing_extensions.Self" | "Self") {
        return class_id.to_owned();
    }
    if !ty.contains("Self") {
        return ty.to_owned();
    }
    let mut out = ty.to_owned();
    for marker in ["typing.Self", "typing_extensions.Self"] {
        if out.contains(marker) {
            out = out.replace(marker, class_id);
        }
    }
    // Also replace bare `Self` when delimited by non-identifier/non-dot boundaries.
    let bytes = out.as_bytes();
    let mut replaced = String::with_capacity(out.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i..].starts_with(b"Self") {
            let left_ok = i == 0
                || !(bytes[i - 1].is_ascii_alphanumeric()
                    || bytes[i - 1] == b'_'
                    || bytes[i - 1] == b'.');
            let right_ok = bytes
                .get(i + 4)
                .is_none_or(|b| !(b.is_ascii_alphanumeric() || *b == b'_' || *b == b'.'));
            if left_ok && right_ok {
                replaced.push_str(class_id);
                i += 4;
                continue;
            }
        }
        let ch = out[i..].chars().next().unwrap();
        replaced.push(ch);
        i += ch.len_utf8();
    }
    replaced
}

/// Unwrap a Python class-object type wrapper (`type[C]`, `typing.Type[A | B]`) into
/// its inner class union arms so member/attribute lookups on a class object dispatch on `C`.
///
/// Args:
/// - `view`: Snapshot used to normalize `type`/`typing.Type` spellings via `library_name`.
/// - `ty`: Candidate type spelling.
///
/// Returns:
/// `Some(arms)` when `ty` is a `type[...]` wrapper, or `None` for ordinary instance types.
pub(super) fn unwrap_type_of<'a>(view: &View, ty: &'a str) -> Option<Vec<&'a str>> {
    let (base, args) = generic(ty)?;
    if matches!(
        view.library_name(base).unwrap_or(base),
        "type" | "builtins.type" | "typing.Type" | "typing_extensions.Type"
    ) {
        Some(parts(args, '|'))
    } else {
        None
    }
}

/// Check whether a resolved Rust `Type::new` path refers to a standard-library smart
/// pointer (`Box`, `Arc`, `Rc`, `Pin`) rather than a user-defined local type.
///
/// Only called after confirming neither `resolved` nor `parent(resolved)` exists in
/// `View::defs`, so a locally defined `struct Box` or imported project `Arc` is never
/// unwrapped.
///
/// Args:
/// - `resolved`: Expanded dotted callee path for a Rust `<Wrapper>::new(...)` call.
///
/// Returns:
/// `true` when `resolved` names `Box::new`, `Arc::new`, `Rc::new`, or `Pin::new` in
/// `std`/`alloc`/`core` or via an unshadowed bare/prelude spelling.
fn is_rust_smart_pointer_new(resolved: &str) -> bool {
    matches!(
        resolved,
        "Box.new"
            | "std.boxed.Box.new"
            | "alloc.boxed.Box.new"
            | "Arc.new"
            | "std.sync.Arc.new"
            | "alloc.sync.Arc.new"
            | "Rc.new"
            | "std.rc.Rc.new"
            | "alloc.rc.Rc.new"
            | "Pin.new"
            | "std.pin.Pin.new"
            | "core.pin.Pin.new"
            | "alloc.pin.Pin.new"
    )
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
    /// Remaining expression/annotation visit budget (starts at 128, or at 256 in
    /// [`View::found_cached`]).
    remaining: usize,
    /// Stack of currently active binding keys (by pointer identity in `Facts::types`)
    /// to break self-referential assignments like `rest = rest.strip()`.
    active: Vec<&'a String>,
    /// Set to `true` whenever a lookup in the current subtree hits a cycle in `active`,
    /// preventing path-dependent partial results from being written to `cache`.
    cycled: bool,
    /// Set to `true` whenever the depth or visit limit cuts off part of the current subtree.
    /// The result alone doesn't always show it: a cut receiver can turn into a plain `"?"`.
    cut: bool,
    /// Set to `true` when a type variable was replaced by its bound. The type is then only what
    /// the value has at least.
    is_bounded: bool,
    /// Optional sink collecting explicit type claims and diagnostic origins.
    evidence: Option<&'a mut Evidence>,
    /// Optional per-file memoization cache shared across queries.
    cache: Option<&'a mut QueryCache>,
}

impl<'a> Lookup<'a> {
    /// Record in `self.cut` that a limit ended this branch of the lookup.
    ///
    /// Returns:
    /// The marker `"?budget"` for the part that was not looked up.
    fn cut_off(&mut self) -> String {
        self.cut = true;
        BUDGET.into()
    }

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
            let clean = clean_origin_name(name);
            let item = json!({"path":path,"content_hash":file.hash,"name":clean,"cause":reason,"start":offset});
            if !info.origins.contains(&item) {
                info.origins.push(item);
            }
        }
    }

    /// Invoke a resolved callable value (`__call__`, or `type[C]` construction) and substitute
    /// any `Self` in its return type with `ty`.
    ///
    /// Args:
    /// - `ty`: Candidate type of the callee expression.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Resulting candidate return types from calling `ty`.
    fn call_value(&mut self, ty: &str, depth: u8) -> Vec<String> {
        if let Some(arms) = unwrap_type_of(self.view, ty) {
            return arms.into_iter().map(str::to_owned).collect();
        }
        if let Some(method) = self.view.member(ty, "__call__") {
            return self
                .result(&method, true, depth + 1)
                .into_iter()
                .map(|r| substitute_self(&r, ty))
                .collect();
        }
        unknown()
    }

    /// Resolve the type produced by referencing or calling an indexed declaration `id`.
    ///
    /// Calling a class (`called == true`) returns `[id]` (an instance). Referencing a Python
    /// class without calling it (`!called`) returns `[type[id]]` so class-object aliases
    /// (`cls = MyClass`, `CLASSES = [MyClass]`) stay distinct from instances (`x = MyClass()`).
    /// In TypeScript and Rust an uncalled class reference returns `[id]`, the same as an instance.
    /// An uncalled class with a companion object returns that object, and an enum entry also
    /// returns its base classes. A type alias returns the types it stands for, called or not.
    /// Other units that are neither classes nor getters return `["?"]` when `!called` because
    /// referencing a function does not invoke it. Recognizes `@contextlib.contextmanager` and
    /// `@contextlib.asynccontextmanager` (including alongside safe stacked decorators such as
    /// `@staticmethod`/`@classmethod`, wrapping the yielded type in `ContextManager`).
    /// When `u.overloads` is non-empty, resolves return types from the overload signatures
    /// (including `u` itself when `u.overload` is true for `.pyi` stub-only overloads).
    /// Records origins for unrecognized decorators, missing return annotations, and imprecise
    /// (`Any`/`any`/`unknown`/`object`) returns. A recognized context-manager function records
    /// no origin for a missing or imprecise return annotation.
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
            if !called && file.language.is_python() {
                return vec![format!("type[{id}]")];
            }
            // As a value, the name of a class with a companion object is that object.
            let companion = self.view.companion(id).filter(|_| !called);
            let mut types = vec![companion.unwrap_or_else(|| id.into())];
            if u.declared.is_entry {
                types.extend(self.view.bases.get(id).into_iter().flatten().cloned());
            }
            return types;
        }
        if let Some((file, alias, value)) = self.view.alias_unit(id) {
            return self.annotation(file, alias, value, depth + 1);
        }
        let kind = self.view.unit_kind(id).unwrap_or(u.kind);
        if !called && kind != "get" {
            return unknown();
        }
        let mut context_mgr = None;
        let mut all_safe = true;
        for raw in &u.decorators {
            let resolved = self.view.resolve(file, parent(&u.name), raw);
            match self.view.library_name(&resolved) {
                Some("contextlib.contextmanager") => context_mgr = Some("typing.ContextManager"),
                Some("contextlib.asynccontextmanager") => {
                    context_mgr = Some("typing.AsyncContextManager")
                }
                _ if !self.view.preserves_decorator(file, u, raw) => {
                    all_safe = false;
                }
                _ => {}
            }
        }
        if let Some(manager) = context_mgr
            && all_safe
        {
            return self
                .annotation(file, &u.name, &u.returns, depth + 1)
                .iter()
                .flat_map(|ty| element(ty, None, false))
                .map(|item| format!("{manager}[{item}]"))
                .collect();
        }
        if !all_safe || (context_mgr.is_none() && !self.view.preserves_result(file, u)) {
            self.origin(file, &u.name, "unrecognized decorator", Some(u.start));
            return unknown();
        }
        if u.returns.is_empty()
            && let Some(value) = &u.declared.returned
        {
            return self.infer(file, &u.name, value, depth + 1);
        }
        if u.returns.is_empty() && u.overloads.is_empty() {
            self.origin(file, &u.name, "missing return annotation", Some(u.start));
            return unknown();
        }
        let mut signatures: Vec<&Unit> = if u.overloads.is_empty() {
            vec![u]
        } else {
            let mut list: Vec<&Unit> = u.overloads.iter().collect();
            if u.overload && !u.returns.is_empty() {
                list.push(u);
            }
            list
        };
        if signatures.is_empty() {
            signatures.push(u);
        }
        let mut out = vec![];
        for signature in signatures {
            let annotated = self.annotation(file, &u.name, &signature.returns, depth + 1);
            if annotated.iter().any(|t| contains_top_type(t)) {
                self.origin(
                    file,
                    &u.name,
                    "imprecise return annotation",
                    Some(signature.start),
                );
            }
            out.extend(annotated);
        }
        out
    }

    /// Estimate candidate types for `expr`, consulting and updating `self.cache` when safe.
    ///
    /// Enforces the depth-24 limit and the visit budget (returning `["?budget"]` when exhausted)
    /// and delegates uncached work to [`Lookup::infer_uncached`].
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local lexical scope for unqualified names.
    /// - `expr`: Source or adapter-normalized expression (`items#0`, `items#iter`, `items#aiter`).
    /// - `depth`: Current recursion depth, starting at 0.
    ///
    /// Returns:
    /// Candidate types, possibly including `"?"` or `"?budget"`. An empty list literal
    /// yields `["list[?]"]`.
    fn infer(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        if depth > 24 || self.remaining == 0 {
            return vec![self.cut_off()];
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
        let prev_cut = self.cut;
        self.cycled = false;
        self.cut = false;
        let result = self.infer_uncached(f, scope, expr, depth);
        let hit_cycle = self.cycled;
        let hit_limit = self.cut;
        self.cycled |= prev_cycled;
        self.cut |= prev_cut;
        // Skip caching when:
        // 1. A cycle was hit: the result depended on which bindings were already on `active`,
        //    so another entry point could legitimately resolve this expression further.
        // 2. A nested call (`depth > 0`) hit a limit: it may have only run out because the
        //    outer query already used most of the visits or of the depth. Caching the partial
        //    result would poison later top-level lookups that start with a fresh budget.
        if let (Some(key), Some(cache)) = (cache_key, &mut self.cache)
            && !hit_cycle
            && (depth == 0 || !hit_limit)
        {
            cache.types.insert(key, result.clone());
        }
        result
    }

    /// Perform one uncached step of expression type inference, consuming one visit from
    /// `self.remaining`.
    ///
    /// A file with [`crate::Facts::scoping`] goes to [`Lookup::infer_scoped`]. For other files it
    /// handles `await` unwrapping (`Promise`/`Awaitable`/`Coroutine` last type arg), `super`,
    /// adapter projection suffixes (`#0`, `#iter`, `#aiter`), local bindings (with cycle
    /// detection, type-claim recording, and `=` deferred expressions in their original scope),
    /// list literals, tuple literals (a Python tuple keeps its positions where they are certain;
    /// otherwise there is one `list[item]` candidate per item type; an empty one is `tuple[]`),
    /// subscripts, stdlib special forms (`iter`/`aiter`, `contextlib.closing`/`aclosing`,
    /// `copy.copy`/`deepcopy`, `typing.cast`), direct definitions, imported module
    /// globals/class attributes, `__call__` on local callables, and dotted member/field lookup
    /// (with `typing.Self`, `ContextManager.__enter__`, `dict` views, and caller-scope
    /// `type_bounds` substitution). Records `"missing callable declaration"` for an unresolved call
    /// without a receiver; an unresolved dotted call such as `lib.make()` does not record it.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local lexical scope for unqualified names.
    /// - `expr`: Source or adapter-normalized expression.
    /// - `depth`: Current recursion depth, starting at 0.
    ///
    /// Returns:
    /// Candidate types, possibly including `"?"` or `"?budget"`. An empty list literal
    /// yields `["list[?]"]`.
    fn infer_uncached(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        self.remaining -= 1;
        if f.facts.scoping.is_some() {
            return self.infer_scoped(f, scope, expr, depth);
        }
        let raw = ungroup(expr.trim());
        if raw == "tuple[]" {
            return vec!["tuple[]".into()];
        }
        let is_rs = f.language.is_rust();
        if let Some(inner) = raw.strip_suffix('?') {
            let results = self.infer(f, scope, inner.trim(), depth + 1);
            if is_rs {
                return results
                    .into_iter()
                    .flat_map(|ty| {
                        if let Some((base, _)) = generic(&ty)
                            && matches!(last(base), "Result" | "Option")
                        {
                            element(&ty, Some(0), false)
                        } else if matches!(ty.as_str(), UNKNOWN | BUDGET) {
                            vec![ty]
                        } else {
                            unknown()
                        }
                    })
                    .collect();
            }
            return results;
        }
        let text = raw.trim_end_matches('!');
        let e = text.strip_prefix("new ").unwrap_or(text).trim();
        if let Some(inner) = e.strip_prefix("await ") {
            return self
                .infer(f, scope, inner, depth + 1)
                .into_iter()
                .flat_map(|ty| {
                    if let Some((base, arg)) = generic(&ty)
                        && matches!(last(base), "Promise" | "Awaitable" | "Coroutine")
                    {
                        let ret = parts(arg, ',').last().copied().unwrap_or(UNKNOWN);
                        return parts(ret, '|').into_iter().map(str::to_owned).collect();
                    }
                    vec![ty]
                })
                .collect();
        }
        if let Some(inner) = e.strip_suffix(".await") {
            return self
                .infer(f, scope, inner.trim(), depth + 1)
                .into_iter()
                .flat_map(|ty| {
                    if let Some((base, arg)) = generic(&ty)
                        && matches!(last(base), "Future" | "IntoFuture")
                    {
                        let inner = arg.strip_prefix("Output=").unwrap_or(arg);
                        return parts(inner, '|').into_iter().map(str::to_owned).collect();
                    }
                    vec![ty]
                })
                .collect();
        }
        if let Some(supers) = self.view.super_candidates(f, scope, e) {
            return supers;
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
            return self.bound(f, key, values, depth);
        }
        if let Some(("", values)) = suffix(e, '[', ']') {
            if values.is_empty() {
                return vec!["list[?]".into()];
            }
            let out: Vec<String> = parts(values, ',')
                .into_iter()
                .filter(|item| !item.is_empty())
                .flat_map(|item| {
                    if let Some(spread) = item.strip_prefix('*') {
                        self.infer(f, scope, spread.trim(), depth + 1)
                            .into_iter()
                            .flat_map(|ty| element(&ty, None, false))
                            .collect::<Vec<_>>()
                    } else {
                        self.infer(f, scope, item, depth + 1)
                    }
                })
                .map(|item| format!("list[{item}]"))
                .collect();
            return if out.is_empty() {
                vec!["list[?]".into()]
            } else {
                out
            };
        }
        if let Some(("", values)) = suffix(e, '(', ')') {
            if values.is_empty() {
                return vec!["tuple[]".into()];
            }
            let mut items = parts(values, ',');
            items.retain(|item| !item.is_empty());
            // In TypeScript this text is a sequence expression, not a tuple. An unpacked
            // iterable has an unknown length, so no later position is known.
            let positional = f.language.is_python()
                && splits_exactly(values)
                && !items.iter().any(|item| item.starts_with('*'));
            let types: Vec<Vec<String>> = items
                .into_iter()
                .map(|item| {
                    if let Some(spread) = item.strip_prefix('*') {
                        self.infer(f, scope, spread.trim(), depth + 1)
                            .into_iter()
                            .flat_map(|ty| element(&ty, None, false))
                            .collect()
                    } else {
                        self.infer(f, scope, item, depth + 1)
                    }
                })
                .collect();
            if positional {
                let slots: Vec<String> = types
                    .iter()
                    .map(|slot| {
                        if slot.is_empty() {
                            UNKNOWN.into()
                        } else {
                            slot.join("|")
                        }
                    })
                    .collect();
                let tuple = format!("tuple[{}]", slots.join(","));
                if fixed_tuple(&tuple).is_some_and(|read| read == slots) {
                    return vec![tuple];
                }
            }
            // Without certain positions every item is a candidate for each of them.
            let out: Vec<String> = types
                .into_iter()
                .flatten()
                .map(|item| format!("list[{item}]"))
                .collect();
            return if out.is_empty() {
                vec!["tuple[]".into()]
            } else {
                out
            };
        }
        if let Some((seq, index)) = suffix(e, '[', ']') {
            return self
                .infer(f, scope, seq, depth + 1)
                .iter()
                .flat_map(|t| element(t, index.parse().ok(), true))
                .collect();
        }
        let call = suffix(e, '(', ')').filter(|(head, _)| !head.is_empty());
        let name = call.map_or(e, |p| p.0).trim_end_matches(['?', '.']);
        if name.is_empty() {
            return unknown();
        }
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
            let decl_class = self.view.declaring_type(&resolved);
            return self
                .result(&resolved, call.is_some(), depth)
                .into_iter()
                .map(|ty| {
                    if self.view.bases.contains_key(decl_class) {
                        substitute_self(&ty, decl_class)
                    } else {
                        ty
                    }
                })
                .collect();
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
                    out.extend(self.call_value(&k, depth));
                }
                return out;
            }
        }
        if f.language.is_python()
            && let Some((_, args)) = call
            && matches!(
                self.view.library_name(&resolved),
                Some("typing.cast" | "typing_extensions.cast" | "cast")
            )
        {
            if let Some(info) = &mut self.evidence
                && let Some((path, _)) = self.view.defs.get(&f.module)
                && let Some(site) = f.facts.sites.iter().find(|s| {
                    s.kind == SiteKind::Call
                        && f.facts.scope_name(s.scope) == scope
                        && s.expr == name
                })
            {
                let item = json!({"path":path,"start":site.start,"content_hash":f.hash,"name":join(scope, e)});
                if !info.claims.contains(&item) {
                    info.claims.push(item);
                }
            }
            let call_args = parts(args, ',');
            let target_ty = call_args
                .iter()
                .find_map(|a| match calls::parse_call_arg(f.language, a) {
                    calls::ParsedArg::Keyword("typ", v) => Some(v),
                    _ => None,
                })
                .or_else(|| {
                    call_args
                        .first()
                        .and_then(|a| match calls::parse_call_arg(f.language, a) {
                            calls::ParsedArg::Positional(v) => Some(v),
                            _ => None,
                        })
                })
                .unwrap_or("")
                .trim_matches(['\'', '"']);
            return self.annotation(f, scope, target_ty, depth + 1);
        }
        if f.language.is_rust()
            && let Some((_, args)) = call
            && !self.view.defs.contains_key(&resolved)
            && !self.view.defs.contains_key(parent(&resolved))
            && is_rust_smart_pointer_new(&resolved)
        {
            let inner = parts(args, ',');
            if inner.len() == 1 && !inner[0].is_empty() {
                return self.infer(f, scope, inner[0], depth + 1);
            }
        }
        if call.is_some() && self.view.binding(f, scope, name).is_some() {
            let mut out = vec![];
            for k in self.infer(f, scope, name, depth + 1) {
                out.extend(self.call_value(&k, depth));
            }
            return out;
        }
        if let Some((recv, raw_member)) = rfind_outer_dot(name) {
            let trimmed_member = raw_member.trim();
            let m = if call.is_some() && trimmed_member.ends_with('>') {
                generic(trimmed_member)
                    .map_or(trimmed_member, |p| p.0)
                    .trim_end_matches('.')
            } else {
                trimmed_member
            };
            let call_args: Vec<&str> = call.map(|(_, args)| parts(args, ',')).unwrap_or_default();
            let mut out = vec![];
            let recv_types: Vec<String> = self
                .infer(f, scope, recv, depth + 1)
                .into_iter()
                .flat_map(|raw_k| {
                    if let Some(arms) = unwrap_type_of(self.view, &raw_k) {
                        arms.into_iter().map(str::to_owned).collect()
                    } else {
                        vec![raw_k]
                    }
                })
                .collect();
            for k in recv_types {
                if k == BUDGET {
                    out.push(k);
                    continue;
                }
                if let Some(id) = self.view.readable_member(&k, m) {
                    let is_getter = self.view.unit_kind(&id) == Some("get");
                    for ty in self.result(&id, call.is_some(), depth) {
                        let resolved = substitute_self(&ty, &k);
                        if call.is_some() && is_getter {
                            out.extend(self.call_value(&resolved, depth));
                        } else {
                            out.push(resolved);
                        }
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
                    && matches!(
                        last(base),
                        "dict"
                            | "Dict"
                            | "Mapping"
                            | "MutableMapping"
                            | "Map"
                            | "ReadonlyMap"
                            | "defaultdict"
                            | "OrderedDict"
                    )
                {
                    let p = parts(args, ',');
                    let key = p.first().unwrap_or(&UNKNOWN);
                    let val = p.get(1).unwrap_or(&UNKNOWN);
                    match m {
                        "keys" => out.push(format!("Iterable[{key}]")),
                        "values" => out.push(format!("Iterable[{val}]")),
                        "items" | "entries" => out.push(format!("Iterable[tuple[{key},{val}]]")),
                        "get" => {
                            out.extend(parts(val, '|').into_iter().map(str::to_owned));
                            let default_expr = call_args
                                .iter()
                                .find_map(|a| match calls::parse_call_arg(f.language, a) {
                                    calls::ParsedArg::Keyword("default", v) => Some(v),
                                    _ => None,
                                })
                                .or_else(|| {
                                    call_args.get(1).and_then(|a| {
                                        match calls::parse_call_arg(f.language, a) {
                                            calls::ParsedArg::Positional(v) if !v.is_empty() => {
                                                Some(v)
                                            }
                                            _ => None,
                                        }
                                    })
                                });
                            if let Some(default_arg) = default_expr {
                                out.extend(self.infer(f, scope, default_arg, depth + 1));
                            }
                        }
                        _ => out.push(UNKNOWN.into()),
                    }
                } else if let Some((base, _)) = generic(&k)
                    && call.is_some()
                    && matches!(last(base), "Option" | "Result")
                    && matches!(m, "unwrap" | "expect" | "unwrap_or")
                {
                    out.extend(element(&k, Some(0), false));
                    if m == "unwrap_or"
                        && let Some(default_arg) = call_args.first()
                        && !default_arg.is_empty()
                    {
                        out.extend(self.infer(f, scope, default_arg, depth + 1));
                    }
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
                        let mut resolved_field = vec![];
                        for ty in self.infer(file, class, m, depth + 1) {
                            if !self.view.defs.contains_key(&ty)
                                && f.facts.type_bounds.contains_key(&join(scope, last(&ty)))
                            {
                                resolved_field.extend(self.annotation(
                                    f,
                                    scope,
                                    last(&ty),
                                    depth + 1,
                                ));
                            } else {
                                resolved_field.push(substitute_self(&ty, &k));
                            }
                        }
                        if call.is_some() {
                            for ft in resolved_field {
                                out.extend(self.call_value(&ft, depth));
                            }
                        } else {
                            out.extend(resolved_field);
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

    /// Find the types recorded for a variable or field: its annotations, and its initializers
    /// in the scope they were written in. Records type claims and unknown annotations.
    ///
    /// Args:
    /// - `f`: File that binds the name.
    /// - `key`: Scoped name in that file's `types`.
    /// - `values`: Its entries.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Candidate types of all entries, or `["?"]` for a value that depends on itself.
    fn bound(
        &mut self,
        f: &'a File,
        key: &'a String,
        values: &'a [String],
        depth: u8,
    ) -> Vec<String> {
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
                out.push(self.cut_off());
                break;
            }
            if let Some(x) = value.strip_prefix('=') {
                let (origin, expr) = x.split_once('\0').unwrap_or((parent(key), x));
                out.extend(self.infer(f, origin, expr, depth + 1));
            } else {
                let resolved = self.annotation(f, parent(key), value, depth + 1);
                if resolved.iter().any(|t| contains_top_type(t)) {
                    self.origin(f, key, "missing or imprecise annotation", None);
                }
                out.extend(resolved);
            }
        }
        self.active.pop();
        out
    }

    /// Resolve a written type annotation in its declaring scope, consuming one budget visit.
    ///
    /// An indexed class (in `View::bases`) keeps only its base name, also when it is called like
    /// one of the wrappers below. Otherwise expands `|` and `Union[...]` into separate
    /// candidates, unwraps single-argument wrappers (`Optional`, `Annotated`, `Final`,
    /// `ClassVar`, `Required`, `NotRequired` — dropping `None` from `Optional[T]` since
    /// `dispatch` rules out `None` anyway), and maps `typeof X` to `type[X]` and `T[]` to
    /// `Array[T]`. In a file with [`crate::Facts::scoping`] no generic type is such a wrapper:
    /// `Optional[T]`, `Union[...]` and those named below keep their name and arguments.
    /// A Python library `Callable[P, R]` becomes `Callable[R]` when every arm of `R` is `None`,
    /// a built-in type or an indexed class; every other `Callable` keeps only its base name.
    ///
    /// `Readonly[T]` and `Partial[T]` become `T`, `NonNullable[T]` becomes `T` without `null`,
    /// `undefined` and `None` (`"?"` when nothing is left), and `Awaited[T]` becomes the last
    /// type argument of a `Promise`, `Awaitable` or `Coroutine`, or `T` itself for other types.
    /// Preserves arguments on other generic types and expands local `type_bounds` and
    /// cross-file `type_aliases`.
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
            return vec![self.cut_off()];
        }
        self.remaining -= 1;
        let raw_ty = ungroup(text.trim());
        if raw_ty.contains('|') {
            let items = parts(raw_ty, '|');
            if items.len() > 1 {
                return items
                    .iter()
                    .flat_map(|item| self.annotation(f, scope, item, depth + 1))
                    .collect();
            }
        }
        let ty = ungroup(raw_ty.trim_matches(['\'', '"']));
        if ty.is_empty() || ty == UNKNOWN {
            return unknown();
        }
        // `...` in `tuple[T, ...]` is no name. Looked up as one, its first component is
        // empty and it turns into the enclosing class or function (`app.Found....`), and
        // then `element` doesn't see a variadic tuple.
        if matches!(ty, "tuple[]" | "...") {
            return vec![ty.into()];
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
        let is_rs = f.language.is_rust();
        if !is_rs
            && let Some(item) = ty.strip_suffix("[]")
            && !item.is_empty()
        {
            return vec![format!(
                "Array[{}]",
                self.annotation(f, scope, item, depth + 1).join("|")
            )];
        }
        if let Some((base, args)) = generic(ty) {
            let items = parts(args, ',');
            let name = self.view.type_name(f, scope, base, items.len());
            if let Some((declaring, alias, value)) = self.view.alias_unit(&name) {
                return self.annotation(declaring, alias, value, depth + 1);
            }
            match last(&name) {
                // A project class can have the name of a wrapper below.
                _ if self.view.bases.contains_key(&name) => return vec![name],
                // The wrappers are types of Python and TypeScript.
                _ if f.facts.scoping.is_some() => {}
                "Optional" | "Annotated" | "Final" | "ClassVar" | "Required" | "NotRequired" => {
                    return self.annotation(f, scope, items[0], depth + 1);
                }
                "Readonly" | "Partial" => {
                    return self.annotation(f, scope, items[0], depth + 1);
                }
                "NonNullable" => {
                    let filtered: Vec<String> = self
                        .annotation(f, scope, items[0], depth + 1)
                        .into_iter()
                        .filter(|t| {
                            !matches!(t.as_str(), "null" | "undefined" | "None" | "NoneType")
                        })
                        .collect();
                    return if filtered.is_empty() {
                        unknown()
                    } else {
                        filtered
                    };
                }
                "Awaited" => {
                    return self
                        .annotation(f, scope, items[0], depth + 1)
                        .into_iter()
                        .flat_map(|t| {
                            if let Some((b, arg)) = generic(&t)
                                && matches!(last(b), "Promise" | "Awaitable" | "Coroutine")
                            {
                                let ret = parts(arg, ',').last().copied().unwrap_or(UNKNOWN);
                                parts(ret, '|').into_iter().map(str::to_owned).collect()
                            } else {
                                vec![t]
                            }
                        })
                        .collect();
                }
                "Union" => {
                    return items
                        .iter()
                        .flat_map(|t| self.annotation(f, scope, t, depth + 1))
                        .collect();
                }
                "Callable" => {
                    // A Python `Callable[P, R]` keeps `R` when every arm of it is `None`, a
                    // built-in type or a class Codalu has read: a call through such a
                    // value can construct a class only if its instance is an `R`
                    // (`View::callable_cannot_construct`). Every other `Callable` loses
                    // its arguments, as before: an `R` that is `Any`, `object`, a type
                    // variable, an awaitable or a class Codalu hasn't read proves nothing.
                    if f.language.is_python()
                        && is_library_callable(&name)
                        && let [_, ret] = items.as_slice()
                    {
                        let arms = self.annotation(f, scope, ret, depth + 1);
                        if !arms.is_empty()
                            && arms.iter().all(|arm| {
                                is_none_or_builtin(arm) || self.view.bases.contains_key(arm)
                            })
                        {
                            return vec![format!("{name}[{}]", arms.join("|"))];
                        }
                    }
                    return vec![name];
                }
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
                self.is_bounded |= bound != UNKNOWN;
                return self.annotation(f, at, bound, depth + 1);
            }
            if at.is_empty() {
                break;
            }
            at = parent(at);
        }
        let resolved = self.view.type_name(f, scope, bare(ty), 0);
        if let Some((declaring, alias, value)) = self.view.alias_unit(&resolved) {
            return self.annotation(declaring, alias, value, depth + 1);
        }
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
    /// Check whether a single decorator spelling on `u` preserves `u`'s declared return type.
    ///
    /// Args:
    /// - `f`: File defining the decorated declaration.
    /// - `u`: Unit carrying written decorator spellings.
    /// - `raw`: One raw decorator spelling from `u.decorators`.
    ///
    /// Returns:
    /// True when `raw` is a known identity/metadata decorator or trusted callable-preserving wrapper.
    pub(super) fn preserves_decorator(&self, f: &File, u: &Unit, raw: &str) -> bool {
        let name = self.resolve(f, parent(&u.name), raw);
        if matches!(
            self.library_name(&name).unwrap_or(&name),
            "property"
                | "staticmethod"
                | "classmethod"
                | "builtins.property"
                | "builtins.staticmethod"
                | "builtins.classmethod"
                | "typing.overload"
                | "typing_extensions.overload"
                | "typing.override"
                | "typing_extensions.override"
                | "typing.final"
                | "typing_extensions.final"
                | "abc.abstractmethod"
                | "functools.lru_cache"
                | "functools.cache"
                | "functools.cached_property"
        ) || (matches!(last(raw), "setter" | "deleter" | "getter")
            && matches!(
                self.unit_kind(&join(&f.module, &u.name)),
                Some("get" | "set" | "delete")
            ))
            || self.preserving_decorators.contains(&name)
        {
            return true;
        }
        let Some((dec_path, _)) = self.defs.get(&name) else {
            return false;
        };
        let dec_file = &self.files[dec_path];
        let Some(d) = self.unit(&name) else {
            return false;
        };
        let Some((_, ty)) = d.params.first() else {
            return false;
        };
        if *ty != d.returns {
            return false;
        }
        let bound_opt = dec_file
            .facts
            .type_bounds
            .get(&join(&d.name, ty))
            .or_else(|| dec_file.facts.type_bounds.get(ty));
        if bound_opt.is_some_and(|t| t.contains("Callable")) {
            return true;
        }
        if let Some((base, args)) = generic(ty)
            && last(base) == "Callable"
        {
            let items = parts(args, ',');
            let Some(&ret) = items.last() else {
                return false;
            };
            let ret_is_var = dec_file.facts.type_bounds.contains_key(&join(&d.name, ret))
                || dec_file.facts.type_bounds.contains_key(ret);
            if ret_is_var {
                return true;
            }
            let declared_ret = self.declared(dec_file, parent(&d.name), ret);
            if declared_ret.iter().any(|t| contains_top_type(t)) {
                return false;
            }
            return !u.returns.is_empty()
                && declared_ret == self.declared(f, parent(&u.name), &u.returns);
        }
        false
    }

    /// Check whether every decorator on `u` is trusted to preserve its declared return type.
    ///
    /// Accepts built-in/stdlib non-transforming decorators (`property`, `staticmethod`,
    /// `classmethod`, `overload`, `override`, `final`, `abstractmethod`, `lru_cache`, `cache`,
    /// `cached_property`, `.setter`/`.deleter`/`.getter`), user-configured
    /// `View::preserving_decorators`, and indexed project decorators whose first parameter
    /// annotation equals their return annotation via a `Callable`-bounded `TypeVar` or
    /// `Callable[P, R]` with a `TypeVar` or matching concrete return type (never untyped
    /// `Callable[..., Any] -> Callable[..., Any]`).
    ///
    /// Args:
    /// - `f`: File defining the decorated declaration.
    /// - `u`: Unit carrying written decorator spellings.
    ///
    /// Returns:
    /// True when every decorator on `u` is trusted to leave `u.returns` valid.
    fn preserves_result(&self, f: &File, u: &Unit) -> bool {
        u.decorators
            .iter()
            .all(|raw| self.preserves_decorator(f, u, raw))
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
            cut: false,
            is_bounded: false,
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
            cut: false,
            is_bounded: false,
            evidence: None,
            cache: None,
        };
        lookup.infer(f, scope, expr, 0)
    }

    /// Find the types that a compiler gives an expression.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local scope where lookup starts.
    /// - `expr`: The expression.
    ///
    /// Returns:
    /// The candidate types. `None` if one of them is only an upper bound, as for the result of
    /// `<T extends Shape> T find()`, or if a limit cut the lookup off.
    pub(super) fn static_types(&self, f: &File, scope: &str, expr: &str) -> Option<Vec<String>> {
        let mut lookup = Lookup {
            view: self,
            remaining: 128,
            active: Vec::new(),
            cycled: false,
            cut: false,
            is_bounded: false,
            evidence: None,
            cache: None,
        };
        let types = lookup.infer(f, scope, expr, 0);
        (!lookup.is_bounded && !lookup.cut).then_some(types)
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
            cut: false,
            is_bounded: false,
            evidence: None,
            cache: Some(cache),
        };
        lookup.infer(f, scope, expr, 0)
    }

    /// Find what a site in a file with [`crate::Facts::scoping`] can run, reusing earlier
    /// type lookups of this query.
    ///
    /// Args:
    /// - `cache`: Per-query memoization table.
    /// - `f`: File containing the site.
    /// - `s`: The site.
    ///
    /// Returns:
    /// The units and receiver types, from a fresh lookup budget.
    pub(super) fn found_cached(
        &self,
        cache: &mut QueryCache,
        f: &File,
        s: &Site,
    ) -> scoping::Found {
        let mut lookup = Lookup {
            view: self,
            remaining: 256,
            active: Vec::new(),
            cycled: false,
            cut: false,
            is_bounded: false,
            evidence: None,
            cache: Some(cache),
        };
        lookup.found(f, s)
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
            cut: false,
            is_bounded: false,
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
    /// Check that a tuple type gives slots only when each bracket in it is a delimiter.
    #[test]
    fn tuple_slots_need_certain_borders() {
        assert_eq!(
            fixed_tuple("tuple[a.X|None,Map<b.Y,c.Z>]"),
            Some(vec!["a.X|None", "Map<b.Y,c.Z>"])
        );
        for ty in [
            "tuple[a.X,...]",
            "tuple[Literal[a>b,c],a.X]",
            "[Map<(a:X)=>Y,K>,a.X]",
            "list[a.X]",
        ] {
            assert_eq!(fixed_tuple(ty), None, "{ty}");
        }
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
