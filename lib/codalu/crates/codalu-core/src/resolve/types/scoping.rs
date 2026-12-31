//! What a name or an expression means in a file with [`crate::Facts::scoping`].
//!
//! A bare name is looked up outwards, one [`Level`] at a time:
//!
//! ```text
//! save(x)   1. local variables and functions, scope by scope
//!           2. members of each implicit receiver: the object of a surrounding function
//!              literal, the receiver of an extension function, the class around the place
//!           3. imports by name
//!           4. File::namespaces: the own package, then packages opened with `*`
//! ```
//!
//! The first level that has the name does not always win. A call goes on outwards if the
//! arguments do not fit, and Codalu compares only their number and names. So a nearer
//! function that takes arguments leaves the farther one possible, and [`Found`] says so.
//!
//! Expressions are written as the adapter normalizes them. Beside names, calls and members
//! these forms exist: `as[T]` is a value of type `T`, `when[a,b]` is `a` or `b`, `x#iter` is an
//! item of `x`, `x#0` its first component, `#0` the first parameter of the function literal
//! around the place, `#it` the same if the source does not name it, `literal[S]` the function
//! literal with the scope `S`, `super[T]` the inherited part from `T`, and `f<T>(x)` a call with
//! a type argument. A function type is `fun[Result,Parameter]`, and
//! `fun.this[Result,Receiver]` if the function has a receiver.
//!
//! C# has four more forms: `x#await` is the result of waiting for `x`, `x#value` is `x` without
//! its `Nullable`, and `parameter[S,f(x)]` is the parameter of `f` that takes the argument with
//! the position or name `S`. A site `x.new` builds an object of the type of `x`.

use super::{
    BUDGET, Lookup, UNKNOWN, element, generic, parts, rfind_outer_dot, suffix, ungroup, unknown,
};
use crate::resolve::{File, Site, SiteKind, View, bare, join, last, parent, scoping};
use crate::{Access, Language, Visibility};

/// Type of an object that only a library declares, so that its name is not known.
const LIBRARY: &str = "?library";

/// What one step outwards offers for a bare name.
enum Level {
    /// A local variable or parameter, with its types.
    Value(Vec<String>),
    /// Types of a value from farther out as a type check nearby narrows them.
    Narrowed(Vec<String>),
    /// Declarations of the name at this place.
    Units(Vec<String>),
    /// Types of an object whose members need no receiver here.
    Receiver(Vec<String>),
}

/// Everything a use of a name can run, as far as the declared types tell.
#[derive(Default)]
pub(in crate::resolve) struct Found {
    /// Units that are no members reached through a receiver, nearest first. False if a nearer
    /// declaration may take the use instead.
    pub units: Vec<(String, bool)>,
    /// Types whose member of this name is used, with the same flag.
    pub receivers: Vec<(String, bool)>,
    /// Extension functions and properties of the name that the place can use, with the flag.
    pub extensions: Vec<(String, bool)>,
    /// True if an object of unknown type around the place may bring more extensions.
    pub open: bool,
    /// True if a local variable has the name and takes the use.
    pub local: bool,
}

/// Check whether a type says nothing.
///
/// Args:
/// - `ty`: Resolved type.
///
/// Returns:
/// True for the unknown type, for a lookup that was cut short, and for a library type without
/// a name.
pub(in crate::resolve) fn is_unknown(ty: &str) -> bool {
    matches!(ty, UNKNOWN | BUDGET | LIBRARY)
}

/// Check whether a type is one that a library declares, though its name is not known.
///
/// Args:
/// - `ty`: Resolved type.
///
/// Returns:
/// True for `this` in a function literal that is passed to a library function.
pub(in crate::resolve) fn is_unnamed_library(ty: &str) -> bool {
    ty == LIBRARY
}

/// Read the parts of a function type.
///
/// Args:
/// - `ty`: Resolved type.
///
/// Returns:
/// The result, the receiver and the parameters; `None` for every other type.
fn function_type(ty: &str) -> Option<(&str, Option<&str>, Vec<&str>)> {
    let (base, args) = suffix(ty, '[', ']')?;
    let mut items = parts(args, ',').into_iter();
    let result = items.next()?;
    match base {
        "fun" => Some((result, None, items.collect())),
        "fun.this" => Some((result, Some(items.next()?), items.collect())),
        _ => None,
    }
}

/// Split the arms of a resolved type into owned strings.
///
/// Args:
/// - `ty`: Resolved type, possibly a union.
///
/// Returns:
/// Its arms.
fn arms(ty: &str) -> Vec<String> {
    parts(ty, '|').into_iter().map(str::to_owned).collect()
}

/// The parts of a callee.
struct Callee<'t> {
    /// Value the function is called on, if one is written.
    receiver: Option<&'t str>,
    /// Bare name, or another expression whose value is called.
    name: &'t str,
    /// Text of the type arguments, if there are any.
    type_arguments: Option<&'t str>,
}

impl<'t> Callee<'t> {
    /// Split a callee.
    ///
    /// Args:
    /// - `text`: Callee without arguments, possibly with type arguments.
    ///
    /// Returns:
    /// Its parts.
    fn new(text: &'t str) -> Self {
        let (head, type_arguments) = match suffix(text, '<', '>') {
            Some((head, arguments)) => (head, Some(arguments)),
            None => (text, None),
        };
        let (receiver, name) = match rfind_outer_dot(head) {
            Some((receiver, name)) => (Some(receiver), name),
            None => (None, head),
        };
        Self {
            receiver,
            name,
            type_arguments,
        }
    }
}

/// Check whether an argument is a function literal.
///
/// Args:
/// - `arg`: Normalized argument.
///
/// Returns:
/// True for one with a scope, and for a function type without a name.
fn is_literal(arg: &str) -> bool {
    arg.starts_with("literal[") || arg.starts_with("as[fun")
}

/// Check whether a value of a function type can be called with some arguments.
///
/// Args:
/// - `ty`: Resolved type of the value.
/// - `args`: Written arguments.
///
/// Returns:
/// False if the number of arguments differs, or a function literal is given for a parameter
/// that is no function. True for a class with an operator for calls.
fn takes(ty: &str, args: &[&str]) -> bool {
    let Some((_, receiver, params)) = function_type(ty) else {
        return true;
    };
    let params: Vec<&str> = receiver.into_iter().chain(params).collect();
    // A receiver can be the implicit one.
    let missing = params.len().saturating_sub(args.len());
    missing <= usize::from(receiver.is_some())
        && args.len() <= params.len()
        && params[missing..]
            .iter()
            .zip(args)
            .all(|(param, arg)| !is_literal(arg) || function_type(param).is_some())
}

/// Split the argument text of a call.
///
/// Args:
/// - `args`: Text between the parentheses.
///
/// Returns:
/// The arguments, none for an empty text.
fn arguments(args: &str) -> Vec<&str> {
    let mut items = parts(args, ',');
    items.retain(|item| !item.is_empty());
    items
}

/// Find the name under which `element` knows a kind of container.
///
/// Args:
/// - `name`: Bare name of a type.
///
/// Returns:
/// `List` for everything that holds items of one type, `Map` for mappings, `tuple` for pairs,
/// and every other name as it is.
fn container(name: &str) -> &str {
    match name {
        "List"
        | "Set"
        | "Collection"
        | "Iterable"
        | "Iterator"
        | "Sequence"
        | "Array"
        | "MutableList"
        | "ArrayList"
        | "MutableSet"
        | "HashSet"
        | "LinkedHashSet"
        | "MutableCollection"
        | "MutableIterable"
        | "ArrayDeque"
        | "LinkedList"
        | "TreeSet"
        | "CopyOnWriteArrayList"
        | "Flow"
        | "StateFlow"
        | "SharedFlow"
        | "Stream"
        | "Optional"
        | "Queue"
        | "Deque"
        | "PriorityQueue"
        | "SortedSet"
        | "NavigableSet"
        | "IEnumerable"
        | "IAsyncEnumerable"
        | "IEnumerator"
        | "ICollection"
        | "IList"
        | "ISet"
        | "IReadOnlyCollection"
        | "IReadOnlyList"
        | "IQueryable"
        | "IOrderedEnumerable"
        | "ReadOnlyCollection"
        | "ObservableCollection"
        | "ImmutableArray"
        | "ImmutableList"
        | "ImmutableHashSet"
        | "ConcurrentBag"
        | "ConcurrentQueue"
        | "ConcurrentStack"
        | "BlockingCollection"
        | "Stack"
        | "Span"
        | "ReadOnlySpan"
        | "MutableStateFlow"
        | "MutableSharedFlow"
        | "Channel" => "List",
        "MutableMap"
        | "HashMap"
        | "LinkedHashMap"
        | "ConcurrentHashMap"
        | "TreeMap"
        | "SortedMap"
        | "NavigableMap"
        | "ConcurrentMap"
        | "WeakHashMap"
        | "Dictionary"
        | "IDictionary"
        | "IReadOnlyDictionary"
        | "ConcurrentDictionary"
        | "SortedDictionary"
        | "ImmutableDictionary" => "Map",
        "Pair" | "Triple" | "Entry" | "KeyValuePair" | "Tuple" | "ValueTuple" => "tuple",
        _ => name,
    }
}

/// Take a container apart, also one whose name `element` does not know.
///
/// Args:
/// - `ty`: Resolved type of the container.
/// - `index`: Position in a pair, or `None` for any item.
/// - `subscript`: True for the value of a mapping, false for the key.
///
/// Returns:
/// Candidate types of the part.
fn part(ty: &str, index: Option<usize>, subscript: bool) -> Vec<String> {
    let Some((base, args)) = generic(ty) else {
        return element(ty, index, subscript);
    };
    let known = container(last(base));
    element(&format!("{known}[{args}]"), index, subscript)
}

/// Give the types of the items that a value yields one after the other.
///
/// Args:
/// - `ty`: Resolved type of the value.
///
/// Returns:
/// The item types. A mapping yields pairs of a key and a value.
fn items(ty: &str) -> Vec<String> {
    // Only a mapping has a key and another part. It yields both as a pair.
    let is_map = generic(ty).is_some_and(|(base, _)| container(last(base)) == "Map");
    if is_map && let Some((_, args)) = generic(ty) {
        return vec![format!("tuple[{args}]")];
    }
    part(ty, None, false)
}

/// Read what a nullable C# value holds.
///
/// Args:
/// - `ty`: Resolved type.
///
/// Returns:
/// `int` for `System.Nullable[int]`, `None` for another type.
fn nullable(ty: &str) -> Option<&str> {
    let (name, content) = generic(ty)?;
    (last(name) == "Nullable").then_some(content)
}

/// Give the type that waiting for a value yields.
///
/// Args:
/// - `ty`: Resolved type of the value.
///
/// Returns:
/// The content of a task; `void` for a task without one, and `"?"` for every other type.
fn awaited(ty: &str) -> Vec<String> {
    let name = last(bare(ty));
    if !matches!(name, "Task" | "ValueTask") {
        return unknown();
    }
    generic(ty).map_or_else(|| vec!["void".into()], |(_, content)| arms(content))
}

/// The parts of a call of a library function.
struct LibraryUse<'t> {
    /// Value the function is called on, or its first argument; `this` without either.
    subject: &'t str,
    /// Written arguments.
    args: &'t [&'t str],
    /// Text of the type arguments.
    type_arguments: Option<&'t str>,
}

/// What a function literal may be passed to ([`Lookup::literal_callees`]).
#[derive(Default)]
struct LiteralCallees {
    /// Functions and constructors of the project.
    functions: Vec<String>,
    /// The only method of an interface, if the literal is its body.
    body_of: Option<String>,
    /// True if the call may go to a function outside the project.
    open: bool,
}

impl<'a> Lookup<'a> {
    /// Find the types of a value in a file with [`crate::Facts::scoping`]. The visit of
    /// [`Lookup::infer_uncached`] pays for it.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local scope of the expression.
    /// - `expr`: Normalized expression, see the module's text.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Candidate types, with `"?"` for each part that is not known.
    pub(super) fn infer_scoped(
        &mut self,
        f: &'a File,
        scope: &str,
        expr: &str,
        depth: u8,
    ) -> Vec<String> {
        let mut types = self.types_of(f, scope, expr, depth);
        // Each call in a chain looks at every type of the one before it. Without this the same
        // types would add up with the length of the chain.
        let mut seen = std::collections::HashSet::new();
        types.retain(|ty| seen.insert(ty.clone()));
        if types.is_empty() { unknown() } else { types }
    }

    /// Do the work of [`Lookup::infer_scoped`].
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-local scope of the expression.
    /// - `expr`: Normalized expression.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Candidate types; none for an expression that leads to no declaration.
    fn types_of(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        let e = ungroup(expr.trim());
        if e.is_empty() || e == UNKNOWN {
            return unknown();
        }
        if let Some((inner, slot)) = e.rsplit_once('#') {
            if inner.is_empty() {
                return self.literal_parameter(f, scope, slot, depth);
            }
            if slot == "iter" {
                let types = self.infer(f, scope, inner, depth + 1);
                if f.language == Language::CSharp {
                    return types.iter().flat_map(|ty| self.walked(ty, depth)).collect();
                }
                return types.iter().flat_map(|ty| items(ty)).collect();
            }
            if slot == "value" {
                // The left side of `count ?? 0`.
                let types = self.infer(f, scope, inner, depth + 1);
                let value = |ty: String| match nullable(&ty) {
                    Some(content) => arms(content),
                    None => vec![ty],
                };
                return types.into_iter().flat_map(value).collect();
            }
            if slot == "await" {
                let types = self.infer(f, scope, inner, depth + 1);
                return types.iter().flat_map(|ty| awaited(ty)).collect();
            }
            if let Ok(index) = slot.parse::<usize>() {
                return self.component(f, scope, inner, index, depth);
            }
        }
        if e == "this" || e.starts_with("this@") {
            return self.this(f, scope, e.strip_prefix("this@"), depth);
        }
        if e == "super" || e.starts_with("super@") || e.starts_with("super[") {
            return self.inherited(f, scope, e, depth);
        }
        if e.contains('.')
            && let Some((key, values)) = self.view.binding(f, scope, e)
        {
            return self.bound(f, key, values, depth);
        }
        if let Some((head, inner)) = suffix(e, '[', ']') {
            return match head {
                "as" => self.annotation(f, scope, inner, depth + 1),
                "parameter" => self.parameter_type(f, scope, inner, depth),
                "literal" => {
                    let result = literal(f, inner).map_or(UNKNOWN, |l| l.result.as_str());
                    let types = self.infer(f, inner, result, depth + 1);
                    vec![format!("fun[{}]", types.join("|"))]
                }
                "when" => parts(inner, ',')
                    .into_iter()
                    .flat_map(|item| self.infer(f, scope, item, depth + 1))
                    .collect(),
                _ => self
                    .infer(f, scope, head, depth + 1)
                    .iter()
                    .flat_map(|ty| self.indexed(ty, inner, depth))
                    .collect(),
            };
        }
        if let Some((callee, args)) = suffix(e, '(', ')')
            && !callee.is_empty()
        {
            return self.called(f, scope, callee, &arguments(args), depth);
        }
        match rfind_outer_dot(e) {
            Some((receiver, name)) => self.member_value(f, scope, receiver, name, depth),
            None => self.bare_value(f, scope, e, None, depth),
        }
    }

    /// Find the types of one component of a value that is taken apart.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Scope of the expression.
    /// - `value`: Expression of the value.
    /// - `index`: Position, counted from 0.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The slot of a pair or list, the constructor parameter of a data class, or what the
    /// class's own `component` function returns.
    fn component(
        &mut self,
        f: &'a File,
        scope: &str,
        value: &str,
        index: usize,
        depth: u8,
    ) -> Vec<String> {
        let mut out = vec![];
        for ty in self.infer(f, scope, value, depth + 1) {
            if !self.view.bases.contains_key(&ty) {
                out.extend(part(&ty, Some(index), false));
                continue;
            }
            if f.language == Language::CSharp {
                out.extend(self.deconstructed(&ty, index, depth));
                continue;
            }
            let name = format!("component{}", index + 1);
            let own = self.view.members(&ty, &name);
            if !own.is_empty() {
                out.extend(self.results(&own, &[], depth));
            } else if let Some((path, i)) = self.view.defs.get(&join(&ty, "constructor"))
                && let file = &self.view.files[path]
                && let Some((_, param)) = file.facts.units[*i].params.get(index)
            {
                out.extend(self.annotation(file, &file.facts.units[*i].name, param, depth + 1));
            } else {
                out.push(UNKNOWN.into());
            }
        }
        out
    }

    /// Find the types of one part of a C# object that is taken apart.
    ///
    /// Args:
    /// - `class`: Class of the project.
    /// - `index`: Position, counted from 0.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The type of the parameter of `Deconstruct`, or of the record's header. Else `["?"]`.
    fn deconstructed(&mut self, class: &str, index: usize, depth: u8) -> Vec<String> {
        let view = self.view;
        let mut ids = view.members(class, "Deconstruct");
        if ids.is_empty()
            && let Some((path, i)) = view.defs.get(class)
        {
            let facts = &view.files[path].facts;
            let name = join(&facts.units[*i].name, "Deconstruct");
            let made = facts.scoping.as_ref().and_then(|s| s.generated.get(&name));
            ids.extend(made.map(|source| join(&view.files[path].module, source)));
        }
        let mut out = vec![];
        for id in ids {
            if let Some((path, i)) = view.defs.get(&id) {
                let file: &'a File = &view.files[path];
                let unit = &file.facts.units[*i];
                let part = unit.params.get(index);
                out.extend(part.map_or_else(unknown, |(_, ty)| {
                    self.annotation(file, &unit.name, ty, depth + 1)
                }));
            }
        }
        if out.is_empty() { unknown() } else { out }
    }

    /// Find the types of the items that a C# `foreach` takes from a value.
    ///
    /// Args:
    /// - `ty`: Resolved type of the value.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// What the enumerator of a project class yields, and the items of a library container.
    fn walked(&mut self, ty: &str, depth: u8) -> Vec<String> {
        let view = self.view;
        if !view.bases.contains_key(ty) {
            return items(ty);
        }
        let mut starts = view.members(ty, "GetEnumerator");
        starts.extend(view.members(ty, "GetAsyncEnumerator"));
        // `IEnumerable.GetEnumerator` is only for those who don't know the class.
        starts.retain(|id| {
            view.unit(id)
                .is_some_and(|u| u.declared.visibility != Visibility::Interface)
        });
        let mut out = vec![];
        for enumerator in self.results(&starts, &[], depth) {
            let own = self.property(&enumerator, "Current", depth);
            out.extend(if own.is_empty() {
                items(&enumerator)
            } else {
                own
            });
        }
        if out.is_empty() { unknown() } else { out }
    }

    /// Find the types of `value[index]`.
    ///
    /// Args:
    /// - `ty`: Resolved type of the value.
    /// - `index`: Written index.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The item of a list, the value of a mapping, or what the class's `get` returns.
    fn indexed(&mut self, ty: &str, index: &str, depth: u8) -> Vec<String> {
        if self.view.bases.contains_key(ty) {
            // An indexer is the function `get` in Kotlin and the property `Item` in C#.
            let mut own = self.view.members(ty, "get");
            own.extend(self.view.members(ty, "Item"));
            return self.results(&own, &arguments(index), depth);
        }
        part(ty, None, true)
    }

    /// Find the declared type of the parameter that an argument is given for.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Scope of the call.
    /// - `place`: Position or name of the argument, a comma, and the call.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types in every function that the call can mean. For a library function that takes an
    /// item of a container, the type of its items, else `["?"]`.
    fn parameter_type(&mut self, f: &'a File, scope: &str, place: &str, depth: u8) -> Vec<String> {
        let Some((slot, call)) = place.split_once(',') else {
            return unknown();
        };
        let Some((callee, args)) = suffix(call, '(', ')') else {
            return unknown();
        };
        let literal = crate::FunctionLiteral {
            callee: callee.to_owned(),
            args: arguments(args).into_iter().map(str::to_owned).collect(),
            expected: String::new(),
            parameters: 0,
            result: String::new(),
        };
        let callees = self.literal_callees(f, scope, &literal, depth);
        let index = slot.parse::<usize>().ok();
        let mut out = vec![];
        for id in &callees.functions {
            let (path, i) = &self.view.defs[id];
            let file = &self.view.files[path];
            let unit = &file.facts.units[*i];
            let found = match index {
                Some(index) => unit.params.get(index).or(unit.params.last()),
                None => unit.params.iter().find(|(name, _)| name == slot),
            };
            if let Some((_, ty)) = found {
                out.extend(self.annotation(file, &unit.name, ty, depth + 1));
            }
        }
        if let Some(index) = index.filter(|_| out.is_empty()) {
            // A value with a function type, `Generator(new(1))`.
            for ty in self.infer(f, scope, callee, depth + 1) {
                let function = self.lambda_type(f, &ty, depth);
                let parameters = function.as_deref().and_then(function_type);
                let given = parameters.and_then(|(_, _, params)| params.get(index).copied());
                out.extend(given.into_iter().flat_map(arms));
            }
        }
        let takes_item = matches!(
            Callee::new(callee).name,
            "Add"
                | "TryAdd"
                | "Insert"
                | "Enqueue"
                | "Push"
                | "Append"
                | "Prepend"
                | "Contains"
                | "Remove"
                | "IndexOf"
        );
        if callees.open && takes_item && out.is_empty() {
            let receiver = Callee::new(callee).receiver;
            let on = receiver.map_or_else(unknown, |on| self.infer(f, scope, on, depth + 1));
            let given = on.iter().flat_map(|ty| items(ty));
            out.extend(given.flat_map(|item| match (generic(&item), index) {
                (Some(("tuple", _)), Some(index)) => part(&item, Some(index), false),
                _ => vec![item],
            }));
        }
        if out.is_empty() { unknown() } else { out }
    }

    /// Find what `this` is.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Scope of the expression.
    /// - `label`: Name after `this@`: a class, an extension function or a function that a
    ///   function literal is passed to.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types of the nearest object with this label.
    fn this(&mut self, f: &'a File, scope: &str, label: Option<&str>, depth: u8) -> Vec<String> {
        let mut out = vec![];
        let mut at = scope;
        while !at.is_empty() {
            let id = join(&f.module, at);
            let fits = |name: &str| label.is_none_or(|label| label == name);
            if self.view.bases.contains_key(&id) {
                if fits(last(at)) {
                    out.push(id);
                    return out;
                }
            } else if let Some((key, values)) = f.facts.types.get_key_value(&join(at, "this")) {
                if fits(last(at)) {
                    out.extend(self.bound(f, key, values, depth));
                    return out;
                }
            } else if let Some(literal) = literal(f, at)
                && fits(Callee::new(&literal.callee).name)
            {
                let (types, absent) = self.literal_this(f, at, depth);
                out.extend(types);
                if !absent {
                    return out;
                }
            }
            at = parent(at);
        }
        out.push(UNKNOWN.into());
        out
    }

    /// Find the base classes that a `super` expression names.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Scope of the expression.
    /// - `expr`: `super`, `super@Class` or `super[Base]`.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The named base, or all base classes in lookup order.
    fn inherited(&mut self, f: &'a File, scope: &str, expr: &str, depth: u8) -> Vec<String> {
        if let Some((_, base)) = suffix(expr, '[', ']') {
            return self.annotation(f, scope, base, depth + 1);
        }
        // A function literal's receiver has no `super`. Only a class has one.
        let label = expr.strip_prefix("super@");
        let mut at = scope;
        loop {
            let class = self.view.enclosing_class(f, at);
            if class.is_empty() {
                return unknown();
            }
            if label.is_none_or(|label| label == last(&class)) {
                return self.view.ancestors(&class)[1..].to_vec();
            }
            at = at.rsplit_once('.').map_or("", |p| p.0);
        }
    }

    /// Find the types of a parameter of the function literal around a scope.
    ///
    /// Args:
    /// - `f`: File containing the literal.
    /// - `scope`: Scope of the literal, or one inside it.
    /// - `slot`: Position counted from 0, or `it` for the parameter that needs no declaration.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types. If the literal may take no parameter, `it` is the one of the next literal
    /// around it.
    fn literal_parameter(
        &mut self,
        f: &'a File,
        scope: &str,
        slot: &str,
        depth: u8,
    ) -> Vec<String> {
        let position = if slot == "it" { "0" } else { slot };
        let (mut types, absent) = self.literal_slot(f, scope, position, depth);
        let mut at = scope;
        while !at.is_empty() && literal(f, at).is_none() {
            at = parent(at);
        }
        let outer = parent(at);
        if slot == "it" && absent && self.view.binding(f, outer, "it").is_some() {
            types.extend(self.infer(f, outer, "it", depth + 1));
        } else if types.is_empty() {
            types.push(UNKNOWN.into());
        }
        types
    }

    /// Find what `this` is in a function literal, reusing an earlier answer.
    ///
    /// Every bare name inside the literal asks for it, and the answer needs the names around
    /// the literal, so that nested literals would ask for the outer ones again and again.
    /// Costs one visit.
    ///
    /// Args:
    /// - `f`: File containing the literal.
    /// - `scope`: Scope of the literal.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types, and true if the literal may have no `this` of its own.
    fn literal_this(&mut self, f: &'a File, scope: &str, depth: u8) -> (Vec<String>, bool) {
        if has_nearest_call(f) {
            return (vec![], true);
        }
        let key = (std::ptr::from_ref(f) as usize, scope.to_owned());
        if let Some(cache) = &self.cache
            && let Some(known) = cache.receivers.get(&key)
        {
            return known.clone();
        }
        if depth > 24 || self.remaining == 0 {
            return (vec![self.cut_off()], true);
        }
        self.remaining -= 1;
        let before = (self.cycled, self.cut);
        (self.cycled, self.cut) = (false, false);
        let found = self.literal_slot(f, scope, "this", depth + 1);
        let whole = !self.cycled && !self.cut;
        self.cycled |= before.0;
        self.cut |= before.1;
        if whole && let Some(cache) = &mut self.cache {
            cache.receivers.insert(key, found.clone());
        }
        found
    }

    /// Find the project's functions that a function literal may be passed to.
    ///
    /// Args:
    /// - `f`: File containing the literal.
    /// - `scope`: Scope around the literal.
    /// - `literal`: The literal, with the call it is passed to.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The functions or constructors, and what else the call can be.
    fn literal_callees(
        &mut self,
        f: &'a File,
        scope: &str,
        literal: &crate::FunctionLiteral,
        depth: u8,
    ) -> LiteralCallees {
        let view = self.view;
        let Callee { receiver, name, .. } = Callee::new(&literal.callee);
        let fits = |id: &String| {
            view.unit(id).is_some_and(|u| {
                let args = literal.args.iter().map(String::as_str);
                !u.params.is_empty() && scoping::fits(f.language, u.call_shape.as_ref(), args)
            })
        };
        let class = view.scoped_name(f, scope, &join(receiver.unwrap_or(""), name));
        if view.bases.contains_key(&class) {
            return LiteralCallees {
                functions: view.variants(&join(&class, "constructor")),
                body_of: self.only_abstract_member(&class),
                open: false,
            };
        }
        let named = view.callables.get(name);
        if named.is_none() && !f.facts.imports.contains_key(name) {
            return LiteralCallees {
                open: true,
                ..LiteralCallees::default()
            };
        }
        let mut ids = vec![];
        let mut open = false;
        let mut near = self.extensions(f, scope, name, depth + 1).0;
        near.retain(fits);
        if let Some(receiver) = receiver {
            for ty in self.infer(f, scope, receiver, depth + 1) {
                if is_unknown(&ty) {
                    return LiteralCallees {
                        functions: named.cloned().unwrap_or_default(),
                        body_of: None,
                        open: true,
                    };
                }
                let mut own = view.members(&ty, name);
                own.retain(fits);
                let answers: Vec<_> = near
                    .iter()
                    .map(|id| (id, view.extends(id, &ty).0))
                    .collect();
                open |= own.is_empty() && !answers.iter().any(|(_, answer)| *answer == "reaches");
                ids.extend(own);
                let fitting = answers
                    .into_iter()
                    .filter(|(_, answer)| *answer != "ruled_out");
                ids.extend(fitting.map(|(id, _)| id.clone()));
            }
        } else {
            let mut around = vec![];
            for level in self.levels(f, scope, name, depth + 1) {
                match level {
                    Level::Units(found) => ids.extend(found),
                    Level::Receiver(types) => {
                        open |= types.iter().any(|ty| is_unknown(ty));
                        ids.extend(types.iter().flat_map(|ty| view.members(ty, name)));
                        around.extend(types);
                    }
                    Level::Value(_) | Level::Narrowed(_) => {}
                }
            }
            ids.retain(|id| fits(id) && !near.contains(id));
            let extends = |id: &String, answers: &[&str]| {
                around
                    .iter()
                    .any(|ty| answers.contains(&view.extends(id, ty).0))
            };
            open |= ids.is_empty() && !near.iter().any(|id| extends(id, &["reaches"]));
            let fitting = near
                .iter()
                .filter(|id| extends(id, &["reaches", "unknown"]));
            ids.extend(fitting.cloned());
        }
        LiteralCallees {
            functions: ids,
            body_of: None,
            open,
        }
    }

    /// Find what the function literal around a scope works with, by the call it is passed to.
    ///
    /// Args:
    /// - `f`: File containing the literal.
    /// - `scope`: Scope of the literal, or one inside it.
    /// - `slot`: `this`, or the position of a parameter counted from 0.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types of the slot, and true if the literal may have no such slot.
    fn literal_slot(
        &mut self,
        f: &'a File,
        scope: &str,
        slot: &str,
        depth: u8,
    ) -> (Vec<String>, bool) {
        let mut at = scope;
        let literal = loop {
            if let Some(literal) = literal(f, at) {
                break literal;
            }
            if at.is_empty() {
                return (unknown(), false);
            }
            at = parent(at);
        };
        let outer = parent(at);
        let index = slot.parse::<usize>().ok();
        if literal.callee.is_empty() {
            let mut types = vec![];
            for ty in self.annotation(f, outer, &literal.expected, depth + 1) {
                let ty = self.lambda_type(f, &ty, depth);
                let Some((_, receiver, params)) = ty.as_deref().and_then(function_type) else {
                    return (unknown(), true);
                };
                let part = index.map_or(receiver, |index| params.get(index).copied());
                types.extend(part.into_iter().flat_map(arms));
            }
            let absent = types.is_empty();
            return (types, absent);
        }
        let Callee { receiver, name, .. } = Callee::new(&literal.callee);
        let view = self.view;
        let callees = self.literal_callees(f, outer, literal, depth);
        let mut out = vec![];
        let mut absent = false;
        if let Some((path, i)) = callees.body_of.and_then(|id| view.defs.get(&id)) {
            let file = &view.files[path];
            let unit = &file.facts.units[*i];
            let part = match index {
                Some(index) => unit.params.get(index).map(|(_, ty)| ty),
                None => unit.declared.receiver.as_ref(),
            };
            match part {
                Some(ty) => out.extend(self.annotation(file, &unit.name, ty, depth + 1)),
                None => absent = true,
            }
        }
        for id in &callees.functions {
            let (path, i) = &view.defs[id];
            let file = &view.files[path];
            let unit = &file.facts.units[*i];
            for (_, ty) in &unit.params {
                for resolved in self.annotation(file, &unit.name, ty, depth + 1) {
                    let resolved = self.lambda_type(file, &resolved, depth);
                    let Some((_, receiver, params)) = resolved.as_deref().and_then(function_type)
                    else {
                        continue;
                    };
                    match index.map_or(receiver, |index| params.get(index).copied()) {
                        Some(ty) => out.extend(arms(ty)),
                        None => absent = true,
                    }
                }
            }
        }
        if !callees.open && (!out.is_empty() || absent) {
            return (out, absent);
        }
        let call = f
            .facts
            .scoping
            .as_ref()
            .and_then(|s| (s.library)(UNKNOWN, name));
        let first = literal.args.iter().find(|arg| !is_literal(arg));
        let subject = receiver.or(first.map(String::as_str)).unwrap_or("");
        let used = LibraryUse {
            subject: if subject.is_empty() { "this" } else { subject },
            args: &[],
            type_arguments: None,
        };
        let slot = match (call, index) {
            // `run { }` on nothing.
            (Some(call), None) if subject.is_empty() && call.this == Some("$subject") => None,
            (Some(call), None) => call.this,
            (Some(call), Some(index))
                if literal.parameters > 1 && call.parameter == Some("$item") =>
            {
                // Two parameters take the key and the value of a mapping, or two of the items.
                let types = self.infer(f, outer, used.subject, depth + 1);
                for ty in &types {
                    for item in items(ty) {
                        match generic(&item) {
                            Some(("tuple", _)) => out.extend(part(&item, Some(index), false)),
                            _ => out.push(item),
                        }
                    }
                }
                return (out, false);
            }
            (Some(call), Some(0)) => call.parameter,
            (Some(_), Some(_)) => Some(UNKNOWN),
            (None, None) => {
                out.push(LIBRARY.into());
                return (out, true);
            }
            (None, Some(_)) => {
                out.extend(unknown());
                return (out, true);
            }
        };
        match slot {
            Some(template) => out.extend(self.filled(f, outer, template, &used, depth)),
            None => absent = true,
        }
        (out, absent)
    }

    /// Find the function that a value of a type is, if a function literal can be given for it.
    ///
    /// Args:
    /// - `f`: File in which the type is written.
    /// - `ty`: Resolved type.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// A function type as it is. For an interface of the project with one method, the type of
    /// that method with the result `?`. For a type outside the project, what the adapter's table
    /// [`crate::Scoping::function_type`] gives. `None` for every other type.
    fn lambda_type(&mut self, f: &'a File, ty: &str, depth: u8) -> Option<String> {
        if function_type(ty).is_some() {
            return Some(ty.to_owned());
        }
        let class = bare(ty);
        if self.view.bases.contains_key(class) {
            let member = self.only_abstract_member(class)?;
            let (path, i) = self.view.defs.get(&member)?;
            let file = &self.view.files[path];
            let unit = &file.facts.units[*i];
            let mut parts = vec![UNKNOWN.to_owned()];
            for (_, ty) in &unit.params {
                parts.push(self.annotation(file, &unit.name, ty, depth + 1).join("|"));
            }
            return Some(format!("fun[{}]", parts.join(",")));
        }
        let lookup = f.facts.scoping.as_ref()?.function_type;
        let args = generic(ty).map_or_else(Vec::new, |(_, args)| parts(args, ','));
        let mut out = lookup(last(class), args.len())?;
        for i in (0..args.len().max(3)).rev() {
            out = out.replace(&format!("${i}"), args.get(i).unwrap_or(&UNKNOWN));
        }
        Some(out)
    }

    /// Fill in a type of the standard library's table.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Scope of the call.
    /// - `template`: A type with the words of [`crate::LibraryCall`].
    /// - `used`: The call's parts.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types.
    fn filled(
        &mut self,
        f: &'a File,
        scope: &str,
        template: &str,
        used: &LibraryUse<'_>,
        depth: u8,
    ) -> Vec<String> {
        if let Some(word) = template.strip_prefix('$')
            && word.bytes().all(|b| b.is_ascii_lowercase())
        {
            return self.word(f, scope, word, used, depth);
        }
        let options = parts(template, '|');
        if options.len() > 1 {
            return options
                .into_iter()
                .flat_map(|option| self.filled(f, scope, option, used, depth))
                .collect();
        }
        let Some((base, args)) = generic(template) else {
            return vec![template.into()];
        };
        let args: Vec<String> = parts(args, ',')
            .into_iter()
            .map(|arg| match arg {
                "$types" => used.type_arguments.unwrap_or(UNKNOWN).to_owned(),
                _ => {
                    let types = self.filled(f, scope, arg, used, depth);
                    if types.is_empty() {
                        UNKNOWN.into()
                    } else {
                        types.join("|")
                    }
                }
            })
            .collect();
        let filled = format!("{base}[{}]", args.join(","));
        if template.contains("$types") {
            return self.annotation(f, scope, &filled, depth + 1);
        }
        vec![filled]
    }

    /// Find the types that one word of [`crate::LibraryCall`] stands for.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Scope of the call.
    /// - `word`: The word without its `$`.
    /// - `used`: The call's parts.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types, `["?"]` for a part the call does not have. Nothing for `elements` if the call
    /// has neither type arguments nor arguments.
    fn word(
        &mut self,
        f: &'a File,
        scope: &str,
        word: &str,
        used: &LibraryUse<'_>,
        depth: u8,
    ) -> Vec<String> {
        let of = match word {
            "argument" => used.args.first().copied().unwrap_or(UNKNOWN),
            "result" => used.args.last().copied().unwrap_or(UNKNOWN),
            _ => used.subject,
        };
        if word == "elements" {
            if let Some(ty) = used.type_arguments {
                return self.annotation(f, scope, ty, depth + 1);
            }
            return used
                .args
                .iter()
                .flat_map(|arg| self.infer(f, scope, arg, depth + 1))
                .collect();
        }
        let types = self.infer(f, scope, of, depth + 1);
        let split = |ty: &String| -> Vec<String> {
            match word {
                "item" => items(ty),
                "key" => items(ty)
                    .iter()
                    .flat_map(|i| part(i, Some(0), false))
                    .collect(),
                "value" => items(ty)
                    .iter()
                    .flat_map(|i| part(i, Some(1), false))
                    .collect(),
                "first" => part(ty, Some(0), false),
                "second" => part(ty, Some(1), false),
                "at" => part(ty, None, true),
                "result" => function_type(ty).map_or_else(unknown, |(result, _, _)| arms(result)),
                _ => vec![ty.clone()],
            }
        };
        types.iter().flat_map(split).collect()
    }

    /// Find the method that a function literal stands for if it is given as an instance of an
    /// interface.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// The only member without a body, or `None` if there are more or none.
    fn only_abstract_member(&self, class: &str) -> Option<String> {
        let mut found = None;
        for owner in self.view.ancestors(class).iter() {
            let prefix = format!("{owner}.");
            let own = self.view.defs.range(prefix.clone()..);
            for (id, _) in own.take_while(|(id, _)| id.starts_with(&prefix)) {
                let unit = self.view.unit(id)?;
                // Every object has these three, so an interface that names them asks for nothing.
                let is_common = matches!(last(id), "equals" | "hashCode" | "toString");
                if parent(id) == owner
                    && unit.kind == "method"
                    && unit.declared.is_abstract
                    && !is_common
                {
                    if found.is_some() {
                        return None;
                    }
                    found = Some(id.clone());
                }
            }
        }
        found
    }

    /// Walk outwards from a place and list what each step offers for a bare name.
    ///
    /// A class that is nested without `inner` has no instance of the class around it. From
    /// there on outwards only objects, nested declarations and companion objects count.
    ///
    /// Args:
    /// - `f`: File containing the place.
    /// - `scope`: Scope of the place.
    /// - `name`: Bare name.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The levels, nearest first, without empty ones. In C# a variable is the last one.
    fn levels(&mut self, f: &'a File, scope: &str, name: &str, depth: u8) -> Vec<Level> {
        let view = self.view;
        let mut out = vec![];
        let mut instance = true;
        let mut at = scope;
        let mut is_hidden = false;
        while !at.is_empty() && !is_hidden {
            let id = join(&f.module, at);
            if view.bases.contains_key(&id) {
                // Nested classes and companion objects are inherited from classes only.
                let order: Vec<String> = view
                    .ancestors(&id)
                    .iter()
                    .filter(|&c| *c == id || !view.unit(c).is_some_and(|u| u.declared.is_interface))
                    .cloned()
                    .collect();
                let has_name = view.members.contains(name);
                let nested = order.iter().filter(|_| has_name).flat_map(|owner| {
                    let mut own = view.variants(&join(owner, name));
                    own.retain(|id| {
                        view.unit(id)
                            .is_some_and(|u| matches!(u.kind, "class" | "alias"))
                    });
                    own
                });
                out.push(Level::Units(nested.collect()));
                if instance || view.unit(&id).is_some_and(|u| u.declared.is_object) {
                    out.push(Level::Receiver(vec![id.clone()]));
                }
                let companions = order.iter().filter_map(|class| view.companion(class));
                out.push(Level::Receiver(companions.collect()));
                instance &= !view.unit(&id).is_some_and(|u| u.is_static);
            } else {
                if let Some((key, values)) = f.facts.types.get_key_value(&join(at, name)) {
                    let types = self.bound(f, key, values, depth);
                    let forward = format!("={}\0{name}", parent(at));
                    if values.contains(&forward) {
                        out.push(Level::Narrowed(types));
                    } else {
                        out.push(Level::Value(types));
                        // A C# variable hides everything of its name, methods too.
                        is_hidden = f.language == Language::CSharp;
                    }
                }
                out.push(Level::Units(view.variants(&join(&id, name))));
                if let Some((key, values)) = f.facts.types.get_key_value(&join(at, "this")) {
                    out.push(Level::Receiver(self.bound(f, key, values, depth)));
                } else if literal(f, at).is_some() {
                    out.push(Level::Receiver(self.literal_this(f, at, depth).0));
                }
            }
            at = parent(at);
        }
        if let Some(raw) = f.facts.imports.get(name).filter(|_| !is_hidden) {
            let options = f.facts.alternatives.get(name);
            let names = options.into_iter().flatten().chain([raw]);
            let names = names.filter(|raw| !raw.is_empty());
            out.push(Level::Units(
                names
                    .flat_map(|raw| view.qualified(f.links.get(raw).unwrap_or(raw)))
                    .collect(),
            ));
        }
        for tier in f.tiers(scope).filter(|_| !is_hidden) {
            out.push(Level::Units(
                tier.iter()
                    .flat_map(|space| view.in_namespace(f, space, name))
                    .collect(),
            ));
        }
        out.retain(|level| match level {
            Level::Value(_) | Level::Narrowed(_) => true,
            Level::Units(items) | Level::Receiver(items) => !items.is_empty(),
        });
        out
    }

    /// Check whether a class or one of its bases stores a value under a name.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    /// - `name`: Bare name.
    ///
    /// Returns:
    /// The file and scoped key of the field, or `None`.
    fn field(&self, class: &str, name: &str) -> Option<(&'a File, &'a String)> {
        let view = self.view;
        if !view.members.contains(name) {
            return None;
        }
        view.ancestors(class).iter().find_map(|owner| {
            let (path, i) = view.defs.get(owner)?;
            let file: &'a File = &view.files[path];
            let key = join(&file.facts.units[*i].name, name);
            file.facts
                .types
                .get_key_value(&key)
                .map(|(key, _)| (file, key))
        })
    }

    /// Find the types that calling some units returns.
    ///
    /// Args:
    /// - `ids`: Functions, classes, properties and aliases.
    /// - `args`: Written arguments of the call.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types of all units that can take the arguments. Calling a property calls its value.
    fn results(&mut self, ids: &[String], args: &[&str], depth: u8) -> Vec<String> {
        let view = self.view;
        let mut out = vec![];
        for id in ids {
            let Some((path, i)) = view.defs.get(id) else {
                continue;
            };
            let file = &view.files[path];
            let unit = &file.facts.units[*i];
            if unit.kind == "get" {
                for ty in self.result(id, false, depth + 1) {
                    out.extend(self.invoked(&ty, args, depth));
                }
            } else if scoping::fits(
                file.language,
                unit.call_shape.as_ref(),
                args.iter().copied(),
            ) {
                out.extend(self.result(id, true, depth + 1));
            }
            // `Price(3)` can also call `invoke` of the companion object.
            if let Some(companion) = view.companion(id) {
                let own = view.members(&companion, "invoke");
                out.extend(self.results(&own, args, depth));
            }
        }
        out
    }

    /// Find the types that calling a value like a function returns.
    ///
    /// Args:
    /// - `ty`: Resolved type of the value.
    /// - `args`: Written arguments of the call.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The result of a function type or of the class's `invoke`, else `["?"]`.
    fn invoked(&mut self, ty: &str, args: &[&str], depth: u8) -> Vec<String> {
        if let Some((result, _, _)) = function_type(ty) {
            return arms(result);
        }
        let own = self.view.members(ty, "invoke");
        if own.is_empty() {
            return unknown();
        }
        self.results(&own, args, depth)
    }

    /// Find the types that a call returns.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Scope of the call.
    /// - `callee`: Callee without arguments.
    /// - `args`: Written arguments.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types of everything the call can run.
    fn called(
        &mut self,
        f: &'a File,
        scope: &str,
        callee: &str,
        args: &[&str],
        depth: u8,
    ) -> Vec<String> {
        let callee = Callee::new(callee);
        let name = callee.name;
        let Some(receiver) = callee.receiver else {
            if name.contains(['(', '[']) {
                let types = self.infer(f, scope, name, depth + 1);
                return types
                    .iter()
                    .flat_map(|ty| self.invoked(ty, args, depth))
                    .collect();
            }
            let found = self.bare_value(f, scope, name, Some(args), depth);
            if !found.is_empty() {
                return found;
            }
            return self.library_result(f, scope, UNKNOWN, &callee, args, depth);
        };
        let path = self.path(f, scope, receiver, name);
        if !path.is_empty() {
            return self.results(&path, args, depth);
        }
        let mut out = vec![];
        for ty in self.infer(f, scope, receiver, depth + 1) {
            if self.may_be_member(&ty, name) {
                out.push(ty);
                continue;
            }
            let own = self.view.members(&ty, name);
            let mut found = self.results(&own, args, depth);
            if found.is_empty()
                && let Some((file, key)) = self.field(&ty, name)
            {
                let (scope, field) = (parent(key), last(key));
                let generated = file.facts.scoping.as_ref().map(|s| &s.generated);
                let is_generated = generated.is_some_and(|all| all.contains_key(key));
                for ty in self.infer(file, scope, field, depth + 1) {
                    if is_generated && function_type(&ty).is_none() {
                        // The accessor of a record has the type of the field.
                        found.push(ty);
                    } else {
                        found.extend(self.invoked(&ty, args, depth));
                    }
                }
            }
            if found.is_empty() {
                let near = self.extensions(f, scope, name, depth).0;
                let near: Vec<_> = near
                    .into_iter()
                    .filter(|id| self.view.extends(id, &ty).0 != "ruled_out")
                    .collect();
                found = self.results(&near, args, depth);
            }
            if found.is_empty() {
                found = self.library_result(f, scope, &ty, &callee, args, depth);
            }
            out.extend(found);
        }
        out
    }

    /// Check whether a name can stand for a member of the project on a value of unknown type.
    ///
    /// Args:
    /// - `ty`: Resolved type of the value.
    /// - `name`: Bare member name.
    ///
    /// Returns:
    /// True if the type is unknown and some class of the project declares the name. Without
    /// such a class the name belongs to an extension that is in sight or to a library.
    fn may_be_member(&self, ty: &str, name: &str) -> bool {
        is_unknown(ty) && self.view.members.contains(name)
    }

    /// Find the types that a function of the standard library returns.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Scope of the call.
    /// - `on`: Resolved type it is called on, `?` without one.
    /// - `callee`: The called function.
    /// - `args`: Written arguments.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types the library's table gives. Without a known one, a capitalized name counts as a
    /// constructor and gives its own type, except in C#; every other name gives `["?"]`.
    fn library_result(
        &mut self,
        f: &'a File,
        scope: &str,
        on: &str,
        callee: &Callee<'_>,
        args: &[&str],
        depth: u8,
    ) -> Vec<String> {
        let call = f
            .facts
            .scoping
            .as_ref()
            .and_then(|s| (s.library)(on, callee.name));
        let Some(call) = call.filter(|call| call.returns != UNKNOWN) else {
            if callee.name.starts_with(char::is_uppercase) && f.language != Language::CSharp {
                // Only constructors and functions that act like one have such names.
                let class = join(callee.receiver.unwrap_or(""), callee.name);
                let arguments = callee.type_arguments.map(|types| format!("[{types}]"));
                let ty = format!("{class}{}", arguments.unwrap_or_default());
                return self.annotation(f, scope, &ty, depth + 1);
            }
            self.origin(f, callee.name, "library call of unknown type", None);
            return unknown();
        };
        if callee.name == "GetValueOrDefault"
            && let Some(receiver) = callee.receiver
        {
            let types = self.infer(f, scope, receiver, depth + 1);
            let contents: Vec<_> = types.iter().filter_map(|ty| nullable(ty)).collect();
            if !contents.is_empty() && contents.len() == types.len() {
                return contents.into_iter().flat_map(arms).collect();
            }
        }
        let first = args.iter().find(|arg| !is_literal(arg));
        let used = LibraryUse {
            // `apply { }` alone works on the implicit receiver.
            subject: callee.receiver.or(first.copied()).unwrap_or("this"),
            args,
            type_arguments: callee.type_arguments,
        };
        self.filled(f, scope, call.returns, &used, depth)
    }

    /// Find the types of `receiver.name` that is read.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Scope of the expression.
    /// - `receiver`: Expression before the dot.
    /// - `name`: Bare name of the member.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types of the property, the nested object or the package member.
    fn member_value(
        &mut self,
        f: &'a File,
        scope: &str,
        receiver: &str,
        name: &str,
        depth: u8,
    ) -> Vec<String> {
        let path = self.path(f, scope, receiver, name);
        if !path.is_empty() {
            return self.read(&path, depth);
        }
        let mut out = vec![];
        for ty in self.infer(f, scope, receiver, depth + 1) {
            if let Some(content) = nullable(&ty) {
                out.extend(match name {
                    "Value" => arms(content),
                    "HasValue" => vec!["bool".into()],
                    _ => unknown(),
                });
                continue;
            }
            if self.may_be_member(&ty, name) {
                out.push(ty);
                continue;
            }
            let found = self.property(&ty, name, depth);
            if !found.is_empty() {
                out.extend(found);
                continue;
            }
            let near = self.extensions(f, scope, name, depth).0;
            let near: Vec<_> = near
                .into_iter()
                .filter(|id| self.view.extends(id, &ty).0 != "ruled_out")
                .collect();
            let found = self.read(&near, depth);
            if !found.is_empty() {
                out.extend(found);
                continue;
            }
            let property = f
                .facts
                .scoping
                .as_ref()
                .and_then(|s| (s.library_property)(&ty, name));
            let property = property.filter(|_| !self.view.bases.contains_key(&ty));
            let used = LibraryUse {
                subject: receiver,
                args: &[],
                type_arguments: None,
            };
            out.extend(property.map_or_else(unknown, |property| {
                self.filled(f, scope, property, &used, depth)
            }));
        }
        out
    }

    /// Find the types of a property or field of a class.
    ///
    /// Args:
    /// - `class`: Resolved type.
    /// - `name`: Bare name.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types, or nothing if the class has no indexed property of that name.
    fn property(&mut self, class: &str, name: &str, depth: u8) -> Vec<String> {
        // A field of a subclass takes the place of a property it overrides, and the other way
        // round, so the class that comes first in the lookup order has the say.
        let view = self.view;
        if !view.members.contains(name) {
            return vec![];
        }
        for owner in view.ancestors(class).iter() {
            let own = view.variants(&join(owner, name));
            let found = self.read(&own, depth);
            if !found.is_empty() {
                return found;
            }
            if let Some((path, i)) = view.defs.get(owner) {
                let file: &'a File = &view.files[path];
                let key = join(&file.facts.units[*i].name, name);
                if let Some((key, values)) = file.facts.types.get_key_value(&key) {
                    return self.bound(file, key, values, depth);
                }
            }
        }
        vec![]
    }

    /// Find the types of declarations that are read as values.
    ///
    /// Args:
    /// - `ids`: Units.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types of the properties and of the objects that classes give access to. Functions give
    /// none, because a bare name does not read them.
    fn read(&mut self, ids: &[String], depth: u8) -> Vec<String> {
        ids.iter()
            .filter(|id| {
                self.view
                    .unit(id)
                    .is_some_and(|u| matches!(u.kind, "get" | "class" | "alias"))
            })
            .cloned()
            .collect::<Vec<_>>()
            .iter()
            .flat_map(|id| self.result(id, false, depth + 1))
            .collect()
    }

    /// Find the types of a bare name that is read or called.
    ///
    /// Args:
    /// - `f`: File containing the name.
    /// - `scope`: Scope of the name.
    /// - `name`: Bare name.
    /// - `args`: Written arguments, if the name is called.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// Types from the nearest level that has the name, and from farther ones as long as a
    /// nearer function may not fit the arguments. Includes `"?"` if an object of unknown type
    /// around the place may have the name too. If no level has the name, a call gives nothing. A
    /// read then gives the types of an imported field or the library class of that name, both
    /// only with [`has_nearest_call`], else `["?"]`.
    fn bare_value(
        &mut self,
        f: &'a File,
        scope: &str,
        name: &str,
        args: Option<&[&str]>,
        depth: u8,
    ) -> Vec<String> {
        let mut out = vec![];
        let mut open = false;
        let separate = has_separate_names(f);
        let nearest = has_nearest_call(f);
        for level in self.levels(f, scope, name, depth) {
            let found = match (level, args) {
                (Level::Value(_), Some(_)) if separate => continue,
                (Level::Value(types) | Level::Narrowed(types), None) => types,
                (Level::Narrowed(_), Some(_)) => continue,
                (Level::Value(types), Some(args)) => {
                    let callable = types.iter().any(|ty| self.is_callable(ty));
                    let found: Vec<_> = types
                        .iter()
                        .filter(|ty| is_unknown(ty) || self.is_callable(ty))
                        .cloned()
                        .collect();
                    let found = found
                        .iter()
                        .flat_map(|ty| self.invoked(ty, args, depth))
                        .collect();
                    if callable {
                        found
                    } else {
                        out.extend(found);
                        continue;
                    }
                }
                (Level::Units(ids), None) => self.read(&ids, depth),
                (Level::Units(ids), Some(args)) => self.results(&ids, args, depth),
                (Level::Receiver(types), _) => {
                    // A library type's member of this name returns no class of the project.
                    open |= types.iter().any(|ty| is_unknown(ty) && ty != LIBRARY);
                    let mut found = vec![];
                    for ty in types.iter().filter(|ty| !is_unknown(ty)) {
                        if let Some(args) = args {
                            let own = self.view.members(ty, name);
                            found.extend(self.results(&own, args, depth));
                            if own.is_empty() {
                                for ty in self.property(ty, name, depth) {
                                    found.extend(self.invoked(&ty, args, depth));
                                }
                            }
                        } else {
                            found.extend(self.property(ty, name, depth));
                        }
                    }
                    found
                }
            };
            let certain = !found.is_empty() && (nearest || args.is_none_or(<[&str]>::is_empty));
            out.extend(found);
            if certain {
                break;
            }
        }
        if nearest && out.is_empty() && args.is_none() {
            out = self.imported_field(f, name, depth);
            // A name can also be a property that a base class of a library has.
            let class = self.view.enclosing_class(f, scope);
            let is_known = separate || !self.view.has_unlisted_base(f, &class);
            if out.is_empty() && is_known && is_class_name(f, name) {
                // `Arrays.sort()` names a class of a library.
                return self.annotation(f, scope, name, depth + 1);
            }
        }
        if open && !out.is_empty() || out.is_empty() && args.is_none() {
            out.push(UNKNOWN.into());
        }
        out
    }

    /// Find the types of a field that a file has imported from its class.
    ///
    /// Args:
    /// - `f`: File that uses the name.
    /// - `name`: Bare name.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The types, for `import static a.B.LIMIT` and for `import static a.B.*`. Nothing without
    /// such an import, or if the class is not indexed.
    fn imported_field(&mut self, f: &'a File, name: &str, depth: u8) -> Vec<String> {
        let options = f.facts.alternatives.get(name).into_iter().flatten();
        let raws = options.chain(f.facts.imports.get(name));
        let one = raws.filter_map(|raw| f.links.get(raw).unwrap_or(raw).rsplit_once('.'));
        let mut classes: Vec<&str> = one.map(|(class, _)| class).collect();
        classes.extend(f.namespaces.iter().flatten().map(String::as_str));
        for class in classes {
            let class = self.view.expand(class);
            if self.view.bases.contains_key(&class) {
                let found = self.property(&class, name, depth);
                if !found.is_empty() {
                    return found;
                }
            }
        }
        vec![]
    }

    /// Check whether a value can be called like a function.
    ///
    /// Args:
    /// - `ty`: Resolved type of the value.
    ///
    /// Returns:
    /// True for a function type and for a class with a member that a call runs.
    fn is_callable(&self, ty: &str) -> bool {
        function_type(ty).is_some() || !self.view.members(ty, "invoke").is_empty()
    }

    /// Find the units that a dotted path of names leads to without reading a value.
    ///
    /// Args:
    /// - `f`: File containing the path.
    /// - `scope`: Scope of the path.
    /// - `receiver`: Everything before the last dot.
    /// - `name`: Last name.
    ///
    /// Returns:
    /// The nested class, object or enum entry, or the top-level declaration behind a package
    /// name. Empty if the path goes through a value.
    fn path(&self, f: &File, scope: &str, receiver: &str, name: &str) -> Vec<String> {
        if !receiver
            .chars()
            .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.'))
        {
            return vec![];
        }
        let view = self.view;
        let owner = view.scoped_name(f, scope, receiver);
        if view.bases.contains_key(&owner) {
            let order = view.ancestors(&owner);
            let nested = order
                .iter()
                .flat_map(|class| view.variants(&join(class, name)));
            return nested
                .filter(|id| {
                    view.unit(id)
                        .is_some_and(|u| matches!(u.kind, "class" | "alias"))
                })
                .collect();
        }
        if has_separate_names(f) {
            // `StoreKt.save()`: the functions of a Kotlin file are in a class named after it.
            let package = f.package().unwrap_or_default();
            for class in [&owner, &scoping::qualify(&package, receiver)] {
                let own = view.variants(&join(class, name));
                if !own.is_empty() {
                    return own;
                }
            }
        }
        if owner != receiver {
            return vec![];
        }
        let project = f.module.split_once("::").map(|p| p.0);
        let full = join(receiver, name);
        if f.language == Language::CSharp && view.public_names.contains(name) {
            // `Tools.Clock` in the namespace `Shop` can mean `Shop.Tools.Clock`.
            let spaces = f.tiers(scope).flatten();
            let mut found = spaces.filter_map(|s| view.packages.get(&scoping::qualify(s, &full)));
            if let Some(ids) = found.next() {
                return ids.clone();
            }
        }
        view.qualified(&project.map_or(full.clone(), |p| format!("{p}::{full}")))
    }

    /// List the extension functions and properties of a name that a place can use.
    ///
    /// Args:
    /// - `f`: File containing the place.
    /// - `scope`: Scope of the place.
    /// - `name`: Bare name.
    /// - `depth`: Current recursion depth.
    ///
    /// Returns:
    /// The units, nearest first, and true if an object of unknown type around the place may
    /// declare more.
    fn extensions(
        &mut self,
        f: &'a File,
        scope: &str,
        name: &str,
        depth: u8,
    ) -> (Vec<String>, bool) {
        let view = self.view;
        if f.language == Language::CSharp {
            return (view.extension_methods_in(f, name), false);
        }
        let mut out = vec![];
        let mut open = false;
        for level in self.levels(f, scope, name, depth) {
            let ids = match level {
                Level::Value(_) | Level::Narrowed(_) => continue,
                Level::Units(ids) => ids,
                Level::Receiver(types) => {
                    open |= types.iter().any(|ty| is_unknown(ty));
                    types.iter().flat_map(|ty| view.members(ty, name)).collect()
                }
            };
            out.extend(
                ids.into_iter()
                    .filter(|id| view.unit(id).is_some_and(|u| u.declared.receiver.is_some())),
            );
        }
        (out, open)
    }

    /// Find everything that one use of a name can run.
    ///
    /// Args:
    /// - `f`: File containing the site.
    /// - `s`: The site: a call, a read or write, or a reference to a function.
    ///
    /// Returns:
    /// The units and receiver types.
    pub(in crate::resolve) fn found(&mut self, f: &'a File, s: &Site) -> Found {
        let mut found = self.found_by_name(f, s);
        if f.language == Language::CSharp {
            self.name_classes(f, s, &mut found);
        }
        found
    }

    /// Settle which C# classes a use means.
    ///
    /// Args:
    /// - `f`: File containing the site.
    /// - `s`: The site.
    /// - `found`: What was found for its name. `Rule` keeps only the class without type parameters,
    ///   if there is one, and not `Rule<T>`. A class with several parts gets all of them. In
    ///   `Color.Mix()` the name can mean the class also where a property `Color` has that type.
    fn name_classes(&mut self, f: &'a File, s: &Site, found: &mut Found) {
        let view = self.view;
        let arity = |id: &String| {
            let unit = view.unit(id).filter(|u| u.kind == "class");
            unit.map(|u| u.declared.arity)
        };
        if s.kind == SiteKind::Receiver && !s.expr.contains('.') {
            let types = self.infer(f, f.facts.scope_name(s.scope), &s.expr, 0);
            let is_named = |ty: &String| {
                view.unit(ty)
                    .is_some_and(|u| u.kind == "class" && last(&u.name) == s.expr.as_str())
            };
            for ty in types.into_iter().filter(is_named) {
                if !found.units.iter().any(|(id, _)| *id == ty) {
                    found.units.push((ty, true));
                }
            }
        }
        let written = s.qualifier.as_ref().and_then(|count| count.parse().ok());
        let written = Some(written.unwrap_or(0));
        if found.units.iter().any(|(id, _)| arity(id) == written) {
            found
                .units
                .retain(|(id, _)| arity(id).is_none() || arity(id) == written);
        }
        let parts: Vec<_> = found
            .units
            .iter()
            .filter_map(|(id, certain)| view.parts.get(id).map(|parts| (parts, *certain)))
            .flat_map(|(parts, certain)| parts.iter().map(move |id| (id.clone(), certain)))
            .collect();
        for part in parts {
            if !found.units.contains(&part) {
                found.units.push(part);
            }
        }
    }

    /// Do the work of [`Lookup::found`] for a use as it is written.
    ///
    /// Args:
    /// - `f`: File containing the site.
    /// - `s`: The site.
    ///
    /// Returns:
    /// The units and receiver types.
    fn found_by_name(&mut self, f: &'a File, s: &Site) -> Found {
        let scope = f.facts.scope_name(s.scope);
        let view = self.view;
        let mut found = Found::default();
        if s.access == Access::New {
            // `constructor() : this(1)` or `: super(1)`.
            let class = view.enclosing_class(f, scope);
            let built = if s.expr == "this" {
                Some(class)
            } else {
                view.bases.get(&class).and_then(|b| b.first().cloned())
            };
            // The first name after the colon of a C# class can be an interface.
            let is_class =
                |class: &String| view.unit(class).is_none_or(|u| !u.declared.is_interface);
            found
                .units
                .extend(built.filter(is_class).map(|class| (class, true)));
            return found;
        }
        if f.language == Language::CSharp && s.access == Access::Path {
            // A type is meant, also if a member has the same name.
            let count = s.qualifier.as_ref().and_then(|count| count.parse().ok());
            let id = view.type_name(f, scope, &s.expr, count.unwrap_or(0));
            if view.defs.contains_key(&id) {
                found.units.push((id, true));
            }
            return found;
        }
        if f.language == Language::CSharp
            && let Some(built) = s.expr.strip_suffix(".new")
        {
            // `Store store = new(1)`: the place says which class is built.
            for ty in self.infer(f, scope, built, 0) {
                if view.bases.contains_key(&ty) {
                    found.units.push((ty, true));
                } else {
                    found.receivers.push((ty, true));
                }
            }
            return found;
        }
        let Callee { receiver, name, .. } = Callee::new(&s.expr);
        let args: Vec<&str> = s.args.iter().map(|a| a.as_str()).collect();
        let Some(receiver) = receiver else {
            self.found_bare(f, s, name, &args, &mut found);
            return found;
        };
        if receiver == "super" || receiver.starts_with("super@") || receiver.starts_with("super[") {
            let mut declared = None;
            let has_body = |id: &String| view.unit(id).is_some_and(|u| !u.declared.is_abstract);
            let classes = self.inherited(f, scope, receiver, 0);
            if has_nearest_call(f) {
                // An overload can come from a class farther up than the nearest one of its name.
                for class in classes {
                    for id in view.variants(&join(&class, name)) {
                        let nearer = found.units.iter().map(|(id, _)| id);
                        if !nearer
                            .clone()
                            .any(|n| has_body(n) && view.is_same_member(n, &id))
                        {
                            found.units.push((id, true));
                        }
                    }
                }
                return found;
            }
            for class in classes {
                let own = view.variants(&join(&class, name));
                if own.iter().any(has_body) {
                    declared = Some(own);
                    break;
                }
                if !own.is_empty() {
                    declared.get_or_insert(own);
                }
            }
            let ids = declared.into_iter().flatten();
            found.units.extend(ids.map(|id| (id, true)));
            return found;
        }
        for id in self.path(f, scope, receiver, name) {
            let companion = view.companion(&id).filter(|_| s.kind != SiteKind::Call);
            found.units.push((id, true));
            found.units.extend(companion.map(|id| (id, true)));
        }
        let mut types = self.infer(f, scope, receiver, 0);
        if s.kind == SiteKind::Reference {
            // `Reader::read` names a member of the class and not of its companion object.
            let class = view.scoped_name(f, scope, receiver);
            types.extend(view.bases.contains_key(&class).then_some(class));
        }
        found
            .receivers
            .extend(types.into_iter().map(|ty| (ty, true)));
        let (extensions, open) = self.extensions(f, scope, name, 0);
        found
            .extensions
            .extend(extensions.into_iter().map(|id| (id, true)));
        found.open = open;
        found
    }

    /// Find everything that one use of a bare name can run.
    ///
    /// Args:
    /// - `f`: File containing the site.
    /// - `s`: The site.
    /// - `name`: Its name.
    /// - `args`: Its arguments.
    /// - `found`: Result to extend.
    fn found_bare(&mut self, f: &'a File, s: &Site, name: &str, args: &[&str], found: &mut Found) {
        let scope = f.facts.scope_name(s.scope);
        let view = self.view;
        let reference = s.kind == SiteKind::Reference;
        let call = matches!(
            s.kind,
            SiteKind::Call | SiteKind::Decorate | SiteKind::Implicit
        );
        let mut certain = true;
        let separate = has_separate_names(f);
        let nearest = has_nearest_call(f);
        // In C# the bare name of a method is a reference to it.
        let mentions = reference || f.language == Language::CSharp && s.kind == SiteKind::Read;
        let is_function = |id: &String| {
            view.unit(id)
                .is_some_and(|u| matches!(u.kind, "function" | "method" | "class"))
        };
        // A function is meant by a call or a reference, never by a plain read.
        let usable = |id: &String| {
            view.defs.get(id).is_some_and(|(path, i)| {
                let file = &view.files[path];
                let unit = &file.facts.units[*i];
                unit.declared.receiver.is_none()
                    && match unit.kind {
                        "function" | "method" => {
                            let args = args.iter().copied();
                            mentions || call && scoping::accepts(f, s, unit, args)
                        }
                        _ => true,
                    }
            })
        };
        for level in self.levels(f, scope, name, 0) {
            let taken = match level {
                Level::Narrowed(_) => false,
                Level::Value(_) if call && separate => false,
                Level::Value(_) if reference => false,
                Level::Value(types) => {
                    let mut callable = types.iter().filter(|ty| self.is_callable(ty)).peekable();
                    let takes = callable.peek().is_some() && callable.all(|ty| takes(ty, args));
                    if !call || takes {
                        found.local = true;
                        return;
                    }
                    false
                }
                Level::Units(ids) => {
                    let before = found.units.len();
                    let has_function = ids.iter().any(is_function);
                    for id in ids.iter().filter(|id| usable(id)) {
                        found.units.push((id.clone(), certain));
                        // The name of a class is its companion object, in a call only if that
                        // can be called.
                        let companion = view
                            .companion(id)
                            .filter(|c| !call || !view.members(c, "invoke").is_empty());
                        found.units.extend(companion.map(|id| (id, certain)));
                    }
                    let extends = ids
                        .into_iter()
                        .filter(|id| view.unit(id).is_some_and(|u| u.declared.receiver.is_some()));
                    found.extensions.extend(extends.map(|id| (id, certain)));
                    found.units.len() > before || call && nearest && has_function
                }
                Level::Receiver(types) => {
                    let mut taken = false;
                    for ty in types {
                        let own = view.members(&ty, name);
                        taken |= if call && separate || nearest && own.iter().any(is_function) {
                            own.iter().any(is_function)
                        } else {
                            own.iter().any(usable) || self.field(&ty, name).is_some()
                        };
                        found.open |= is_unknown(&ty);
                        let extends = own.into_iter().filter(|id| {
                            view.unit(id).is_some_and(|u| u.declared.receiver.is_some())
                        });
                        found.extensions.extend(extends.map(|id| (id, certain)));
                        found.receivers.push((ty, certain));
                    }
                    taken
                }
            };
            if taken {
                if !reference && (!call || nearest || args.is_empty()) {
                    return;
                }
                certain = false;
            }
        }
    }
}

/// Look up the function literal that a scope belongs to.
///
/// Args:
/// - `f`: File containing the scope.
/// - `scope`: File-local scope name.
///
/// Returns:
/// The literal, or `None` if the scope is another kind.
fn literal<'f>(f: &'f File, scope: &str) -> Option<&'f crate::FunctionLiteral> {
    f.facts.scoping.as_ref()?.literals.get(scope)
}

/// Check whether a bare name that leads to no declaration is the name of a class.
///
/// Args:
/// - `f`: File in which it is written, in a language with [`has_nearest_call`].
/// - `name`: The name.
///
/// Returns:
/// True for one of the implicit package, and for one that is written like a class and not like a
/// constant. False if the file imports single members of classes that could have the name.
fn is_class_name(f: &File, name: &str) -> bool {
    let in_class = |raw: &str| {
        let owner = raw.rsplit_once('.').map_or("", |(owner, _)| owner);
        last(owner).starts_with(char::is_uppercase)
    };
    let imports = &f.facts.imports;
    let stars = f.facts.alternatives.get("*").into_iter().flatten();
    let mut opened = stars.chain(imports.get("*"));
    if imports.get(name).is_some_and(|raw| in_class(raw))
        || !imports.contains_key(name) && opened.any(|raw| in_class(raw))
    {
        return false;
    }
    let scoping = f.facts.scoping.as_ref();
    let is_known = |s: &crate::Scoping| (s.is_final)(name) || (s.implicit_package)(name).is_some();
    name.starts_with(char::is_uppercase)
        && (scoping.is_some_and(is_known) || name.contains(char::is_lowercase))
}

/// Check whether functions and variables have separate names in a file's language.
///
/// Args:
/// - `f`: The file.
///
/// Returns:
/// [`crate::Scoping::separate_names`], false without scoping.
pub(in crate::resolve) fn has_separate_names(f: &File) -> bool {
    f.facts.scoping.as_ref().is_some_and(|s| s.separate_names)
}

/// Check whether a call means the nearest function of its name in a file's language.
///
/// Args:
/// - `f`: The file.
///
/// Returns:
/// [`crate::Scoping::nearest_call`], false without scoping.
pub(in crate::resolve) fn has_nearest_call(f: &File) -> bool {
    f.facts.scoping.as_ref().is_some_and(|s| s.nearest_call)
}

/// Check whether a library type can know nothing of the project.
///
/// Args:
/// - `f`: File whose language has the type.
/// - `ty`: Resolved name of the type.
///
/// Returns:
/// [`crate::Scoping::is_platform_type`] for the type, false without scoping.
pub(in crate::resolve) fn platform_type(f: &File, ty: &str) -> bool {
    let scoping = f.facts.scoping.as_ref();
    scoping.is_some_and(|scoping| (scoping.is_platform_type)(ty))
}

/// Check whether nothing can derive from a library type.
///
/// Args:
/// - `f`: File whose language has the type.
/// - `ty`: Resolved type.
///
/// Returns:
/// True for the types the adapter's table names.
pub(in crate::resolve) fn is_final(f: &File, ty: &str) -> bool {
    f.facts
        .scoping
        .as_ref()
        .is_some_and(|scoping| (scoping.is_final)(ty))
}

impl View {
    /// Decide whether an extension function can be called on a value of a type.
    ///
    /// Args:
    /// - `id`: The extension function or property.
    /// - `ty`: Resolved type of the value.
    ///
    /// Returns:
    /// `"reaches"`, `"unknown"` or `"ruled_out"`, and the reason.
    pub(in crate::resolve) fn extends(&self, id: &str, ty: &str) -> (&'static str, String) {
        let Some((path, i)) = self.defs.get(id) else {
            return ("ruled_out", format!("{id} is not in this view"));
        };
        let file = &self.files[path];
        let unit = &file.facts.units[*i];
        let receiver = unit.declared.receiver.as_deref().unwrap_or(UNKNOWN);
        if is_unnamed_library(ty)
            && self
                .bases
                .contains_key(&self.scoped_name(file, &unit.name, bare(receiver)))
        {
            return ("ruled_out", "used on an object of a library type".into());
        }
        if is_unknown(ty) {
            return ("unknown", "type of the receiver is not known".into());
        }
        let mut best = ("ruled_out", format!("{ty} is no {receiver}"));
        for wanted in self.declared(file, &unit.name, receiver) {
            let (is, wants) = (bare(ty), bare(&wanted));
            let indexed = (self.bases.contains_key(is), self.bases.contains_key(wants));
            let order = self.ancestors(is);
            let below = order.iter().any(|base| last(bare(base)) == last(wants))
                || !indexed.0 && !indexed.1 && container(last(is)) == container(last(wants));
            let answer = if is_unknown(&wanted) || scoping::is_top_type(wants) || below {
                return ("reaches", format!("{id} extends {receiver}"));
            } else if is_final(file, is) && (indexed.1 || is_final(file, wants)) {
                continue;
            } else {
                match indexed {
                    // Only what an indexed class names as a base is one.
                    (true, true) => continue,
                    (true, false) if order.iter().all(|base| self.bases.contains_key(base)) => {
                        continue;
                    }
                    (false, true)
                        if !self.may_have_unread_subclass(wants) || platform_type(file, is) =>
                    {
                        continue;
                    }
                    _ => ("unknown", format!("{ty} may be a {receiver}")),
                }
            };
            best = answer;
        }
        best
    }
}
