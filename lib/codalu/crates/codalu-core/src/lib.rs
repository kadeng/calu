//! Index syntax once and resolve names separately for each checkout.
//!
//! An import can start pointing elsewhere while the importing file keeps the
//! same bytes. Language adapters build [Facts] from decoded source. The worker
//! assigns each file a module and links its imports. [resolve::View] combines
//! those files to answer queries for one version of the checkout.
//!
//! All spans are half-open byte ranges in the same UTF-8 buffer. Adapters
//! must keep offsets and table indices within `u32`. The core reads no files
//! and never executes the code it describes.

use compact_str::CompactString;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use thin_vec::ThinVec;
pub mod resolve;

/// Identify a byte sequence independently of its file name.
///
/// Args:
/// - `bytes`: Exact bytes to hash, including any encoding marker.
///
/// Returns:
/// The 64 lower-case hexadecimal digits of the BLAKE3 digest.
pub fn digest(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}

/// Relaxed call signature used for structural protocol matching.
/// Ignores return types and parameter types so adapters don't need full subtyping.
#[derive(Default, Debug, Clone, PartialEq, Eq)]
pub struct CallShape {
    /// Minimum required positional arguments (excluding implicit `self`/`cls`).
    pub min_pos: u32,
    /// Maximum positional arguments accepted, or `None` when variadic or unchecked.
    pub max_pos: Option<u32>,
    /// Parameter names that can be passed by keyword.
    pub kw_names: Vec<String>,
    /// Keyword-only parameter names declared by this callable.
    pub kw_only_names: Vec<String>,
    /// Keyword-only parameter names that have no default and must be supplied.
    pub required_kw: Vec<String>,
    /// True when the callable accepts arbitrary `**kwargs`.
    pub has_kwargs: bool,
}

impl CallShape {
    /// Decide whether an implementation signature could satisfy a protocol signature.
    /// Allows extra optional arguments and positional parameter renames, while
    /// catching added required parameters and mismatched keyword-only names.
    ///
    /// Args:
    /// - `decl`: Signature required by the protocol method.
    /// - `implementation`: Signature provided by the candidate class method.
    ///
    /// Returns:
    /// True when a call valid for `decl` could be accepted by `implementation`.
    pub fn matches_protocol(decl: &Self, implementation: &Self) -> bool {
        if implementation.min_pos > decl.min_pos {
            return false;
        }
        if let (Some(dmax), Some(imax)) = (decl.max_pos, implementation.max_pos)
            && imax < dmax
        {
            return false;
        }
        if !implementation.has_kwargs {
            for kw in &decl.kw_only_names {
                if !implementation.kw_names.contains(kw) {
                    return false;
                }
            }
        }
        if !decl.has_kwargs {
            for kw in &implementation.required_kw {
                if !decl.kw_names.contains(kw) {
                    return false;
                }
            }
        }
        true
    }
}

/// One reviewable declaration. Names include lexical parents, e.g. `Circle.draw`.
/// The module has the empty name. Missing syntax leaves empty fields, so an
/// empty signature doesn't imply zero parameters.
#[derive(Default, Debug, Serialize, Clone)]
pub struct Unit {
    /// File-local name with a numeric suffix for repeated declarations.
    pub name: String,
    /// Adapter tag such as `module`, `class` or `function`.
    pub kind: &'static str,
    /// First byte of the declaration, including any attached decorators.
    pub start: u32,
    /// First byte after the declaration.
    pub end: u32,
    /// Declaration header extracted by the adapter, without the body.
    pub signature: String,
    /// Documentation attached to this declaration, including any retained markup.
    pub doc: String,
    /// Written bases, implemented interfaces or traits in adapter order.
    pub bases: Vec<String>,
    /// Declared result type before applying any wrapper.
    pub returns: String,
    /// Language contract to check once per implementation, e.g. iteration.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub convention: Option<String>,
    /// Parameter names and type spellings in declaration order. A type can be empty.
    pub params: Vec<(String, String)>,
    /// Minimum and maximum written arguments for a bound invocation. Absent
    /// for variadic or wrapped signatures and when the adapter can't tell.
    #[serde(skip)]
    pub bound_arity: Option<(u32, u32)>,
    /// Relaxed call signature for structural protocol matching. Absent when a
    /// wrapper or overload set makes the accepted arguments uncertain.
    #[serde(skip)]
    pub call_shape: Option<CallShape>,
    /// Written decorators. An unfamiliar wrapper can invalidate the declared result type.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub decorators: Vec<String>,
    /// Earlier signatures merged into this declaration in source order.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub overloads: Vec<Unit>,
    /// Whether the next same-name definition can absorb this signature.
    #[serde(skip)]
    pub overload: bool,
    /// True for an optional interface or object-type member (`foo?: T` / `foo?(): void`)
    /// that isn't required for structural protocol conformance.
    #[serde(skip)]
    pub optional: bool,
    /// Own-text digest after [`Facts::finish`]. Includes documentation and child names.
    pub hash: String,
}

/// An annotated class field that might contribute to a generated constructor.
/// A decorator is resolved only after linking imports in the whole view.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConstructorField {
    /// Field name, also used by keyword arguments and subclass overrides.
    pub name: String,
    /// Annotation as written, including any InitVar or ClassVar wrapper.
    pub annotation: String,
    /// False for a field explicitly excluded from the generated signature.
    pub init: bool,
    /// Explicit keyword-only setting, or None to inherit the class default.
    pub keyword_only: Option<bool>,
}

/// Index into the owning file. A lambda can introduce parameters without
/// becoming a review unit of its own.
#[derive(Debug, PartialEq, Eq, Copy, Clone)]
pub enum Scope {
    /// Look up names in `Facts::units` at this index.
    Unit(u32),
    /// Look up names in `Facts::local_scopes` at this index.
    Local(u32),
}

/// What the syntax alone guarantees about the name before a member.
/// Where a language allows both meanings, leave the choice to lookup.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Access {
    /// The spelling can denote either a namespace or a receiver.
    Unspecified,
    /// A module or type path such as Rust `codec::encode`.
    Path,
    /// A method on a value such as Rust `codec.encode()`.
    Method,
}

/// Operation recorded by an adapter or established during lookup.
/// Keep the kind separate from the answer. For example, a reference
/// and a call can both reach the same target.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SiteKind {
    /// Explicit call before resolving constructors or callback idioms.
    Call,
    /// Use of a constructor, identified during resolution.
    Construct,
    /// A value used without a direct call, such as a callback argument.
    Reference,
    /// A simple name used as the receiver of a separate member operation.
    Receiver,
    /// Value read from a member, including a getter.
    Read,
    /// Value assigned to a member, including a setter.
    Write,
    /// Member removal, possibly invoking a deleter.
    Delete,
    /// Application of a decorator to a definition.
    Decorate,
    /// Import or re-export that can run a module.
    Import,
    /// Import under another name, retained for reverse lookup.
    Alias,
    /// Operation that can invoke a member indirectly, such as entering a context.
    Implicit,
    /// Initial assignment to a declared slot. Supplies structural evidence.
    Assign,
    /// Returned value offered to a declared result type.
    Return,
    /// Choice of a concrete implementation, reported on request or for open contracts.
    Select,
    /// Value passed to a dependency that may use it through a callback.
    HandOver,
    /// Qualified name written in a string or configuration.
    NameInText,
    /// Source file selected by a path in a configuration file. It may use only part of the file.
    SourcePath,
    /// A macro that embeds another file as code, text or bytes.
    Include,
    /// Literal spelling used in a dynamic lookup.
    Lookup,
    /// Word candidate from a file that failed to parse.
    Text,
    /// Word in unexpanded macro input. The token alone can't establish dispatch.
    Macro,
}

/// One possible use. Its destination can differ between views and may remain
/// unknown in both.
#[derive(Debug, PartialEq)]
pub struct Site {
    /// Index of the unit to review if this use matters.
    pub owner: usize,
    /// Where lookup starts. Class bodies and lambdas can differ from `owner`.
    pub scope: Scope,
    /// Which namespace can supply this site, when syntax distinguishes them.
    pub access: Access,
    /// First byte of the expression or token that supplies the evidence.
    pub start: u32,
    /// First byte after that expression or token.
    pub end: u32,
    /// Operation such as `call`, `read`, `assign`, `return` or a fallback `text` hit.
    pub kind: SiteKind,
    /// Lookup expression, possibly normalized by the adapter.
    pub expr: CompactString,
    /// Call arguments in source order. For a typed assignment or return, element
    /// zero holds the expected type.
    pub args: ThinVec<CompactString>,
    /// Explicit trait qualifier for Rust UFCS (`<Type as Trait>::method`).
    pub qualifier: Option<CompactString>,
}

/// What the parser can diagnose before import and receiver lookup.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LintKind {
    /// A named function or method lacks a required input or result type.
    Boundary,
    /// A computed property or attribute cannot be found by searching a spelling.
    DynamicLookup,
}

/// How Python can use a declaration supplied by an extension library.
/// A matching name alone never proves that Python loaded this extension.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PythonOperation {
    /// A class can be imported, passed as a value or called.
    Class,
    /// A free function, bound method or associated function.
    Callable,
    /// Calling the class can invoke this method.
    Constructor,
    /// Reading a property can invoke this method.
    Getter,
    /// Writing a property can invoke this method.
    Setter,
}

/// A public spelling declared by a binding library in another language.
/// Retain the library for the caller who needs to check the registration.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PythonExport {
    /// Library whose source convention produced this candidate.
    pub library: &'static str,
    /// Final Python identifier, including any rename. Constructors use the class name.
    pub name: String,
    /// Which kinds of uses to look for in Python.
    pub operation: PythonOperation,
}

/// An implementation whose type is declared elsewhere. Imports in the
/// implementation's scope determine both the receiver and the contract.
/// A block with no methods can still supply a trait's default behavior.
#[derive(Debug, Eq, PartialEq)]
pub struct ImplBlock {
    /// File-local namespace containing the block.
    pub scope: String,
    /// Written type path before resolving imports.
    pub receiver: String,
    /// Trait path, absent for inherent methods.
    pub contract: Option<String>,
    /// Indices of the methods in this file's unit table.
    pub methods: Vec<usize>,
    /// Trait bounds for a blanket `impl<T: Bound> Trait for T`, empty for concrete impls.
    pub blanket_bounds: Vec<String>,
}

/// Syntax retained for one decoded file. Keys for local declarations include
/// the lexical scope and omit the module. Keep the tables together because
/// scopes, sites and owners refer to each other by index.
#[derive(Debug, Default)]
pub struct Facts {
    /// Offsets of LF bytes. Count preceding entries to get a zero-based line.
    pub newlines: Vec<u32>,
    /// Final spelling to indices in `sites`, in insertion order.
    pub uses: std::collections::HashMap<CompactString, ThinVec<u32>>,
    /// Module at index zero, then each declaration before its children.
    pub units: Vec<Unit>,
    /// Candidate uses, including implicit operations and unresolved text hits.
    pub sites: Vec<Site>,
    /// Names of expression scopes, indexed by [`Scope::Local`].
    pub local_scopes: Vec<String>,
    /// Scoped name to raw destination. An empty destination means lookup is ambiguous.
    pub imports: BTreeMap<String, String>,
    /// JavaScript binding to (module specifier, export name). Linking needs the view.
    pub specifiers: BTreeMap<String, (String, String)>,
    /// Names the adapter saw exported explicitly.
    pub exports: BTreeSet<String>,
    /// File-local declaration ID to a possible spelling in Python clients.
    pub python_exports: BTreeMap<String, PythonExport>,
    /// Method IDs to external declarations. These obligations don't replace caller lookup.
    pub external_contracts: BTreeMap<String, String>,
    /// Blocks to attach after linking this file's imports.
    pub impl_blocks: Vec<ImplBlock>,
    /// File-local method unit name to its raw trait path from `impl Trait for Type`.
    pub impl_traits: BTreeMap<String, String>,
    /// Module specifiers from wildcard re-exports in source order.
    pub export_all: Vec<String>,
    /// Possible import targets when one spelling has several bindings.
    pub alternatives: BTreeMap<String, Vec<String>>,
    /// Simple assignments that may forward a reference. Different branches
    /// can give one name several possible destinations.
    pub value_aliases: BTreeMap<String, Vec<String>>,
    /// Class and decorator spellings to keyword arguments. An empty keyword
    /// means the decorator received a dictionary of options via **kwargs.
    pub decorator_keywords: BTreeMap<(String, String), BTreeMap<String, String>>,
    /// Annotated fields of decorated classes in source order. Only classes
    /// with a recognized constructor generator supply signature evidence.
    pub constructor_fields: BTreeMap<String, Vec<ConstructorField>>,
    /// Module-level literal tables, with the key and callback spellings of
    /// each named entry. A mutation can change the target after registration.
    pub callback_tables: BTreeMap<String, Vec<(String, String)>>,
    /// Calls through a subscript, paired with the table expression before
    /// the brackets. The index refers to the call in `sites`.
    pub indexed_calls: Vec<(usize, String)>,
    /// Candidate types by scoped name. `?` means unknown. A leading `=` records
    /// a value to resolve later, optionally preceded by its scope and a NUL.
    pub types: BTreeMap<String, Vec<String>>,
    /// Upper bound of each type parameter by scoped name.
    pub type_bounds: BTreeMap<String, String>,
    /// Explicit type aliases, resolved in their declaring scope. A generic
    /// alias without support for substitution has the value `?`.
    pub type_aliases: BTreeMap<String, String>,
    /// Types selected by tests or patterns, keyed by (owner index, operand).
    pub guards: BTreeMap<(usize, String), Vec<String>>,
    /// Classes with an index signature or fallback for missing members.
    pub dynamic: BTreeSet<String>,
    /// Inline `# codalu: implements Proto` bindings: (class local name, raw protocol spelling, start, end).
    pub declared_bindings: Vec<(String, String, u32, u32)>,
    /// Offset of an explicit type claim by scoped name, for diagnostics and evidence.
    pub claims: BTreeMap<String, u32>,
    /// Reasons this file can't support a complete answer, even when no sites match.
    pub gaps: Vec<String>,
    /// Start byte, category and diagnostic text supplied by the adapter.
    pub lint: Vec<(u32, LintKind, String)>,
    /// Raw text retained for resolver configuration files such as `tsconfig.json`.
    pub raw_config: Option<String>,
}

/// Build one qualified name without introducing empty components.
///
/// Args:
/// - `scope`: Enclosing module or lexical name, possibly empty.
/// - `name`: Local name or dotted suffix, possibly empty.
///
/// Returns:
/// Both components joined with a dot, or the nonempty side when either is empty.
pub fn join(scope: &str, name: &str) -> String {
    if scope.is_empty() {
        name.into()
    } else if name.is_empty() {
        scope.into()
    } else {
        format!("{scope}.{name}")
    }
}

impl Facts {
    /// Separate each declaration's own changes from edits inside its children.
    /// A parent's digest includes its documentation, own source and direct
    /// children's names. A body edit confined to a child leaves it unchanged.
    ///
    /// Declarations must follow nesting order. Crossing spans can't reliably
    /// separate a child's text. Out-of-range offsets can panic.
    ///
    /// Args:
    /// - `text`: Original UTF-8 source from which all ranges were taken.
    ///
    /// Returns:
    /// The same file facts with final own-text hashes on all units.
    pub fn finish(mut self, text: &str) -> Self {
        let mut children = vec![Vec::new(); self.units.len()];
        let mut stack = vec![0];
        for (i, u) in self.units.iter().enumerate().skip(1) {
            while stack.len() > 1 && self.units[*stack.last().unwrap()].end <= u.start {
                stack.pop();
            }
            children[*stack.last().unwrap()].push(i);
            stack.push(i);
        }
        for (i, nested) in children.iter().enumerate() {
            let unit = &self.units[i];
            let mut hash = blake3::Hasher::new();
            hash.update(unit.doc.as_bytes());
            let mut start = unit.start as usize;
            for &j in nested {
                let child = &self.units[j];
                if (child.start as usize) < start || child.end > unit.end {
                    continue;
                }
                hash.update(&text.as_bytes()[start..child.start as usize]);
                hash.update(b"\0")
                    .update(child.name.as_bytes())
                    .update(b"\0");
                start = child.end as usize;
            }
            hash.update(&text.as_bytes()[start..unit.end as usize]);
            self.units[i].hash = hash.finalize().to_hex().to_string();
        }
        // Most files live for the entire session. Drop spare capacity
        // left by the last growth of the two largest per-file arrays.
        self.sites.shrink_to_fit();
        self.units.shrink_to_fit();
        self
    }

    /// Set up the top-level owner and line offsets before parsing a file.
    ///
    /// Args:
    /// - `text`: Decoded UTF-8 source with byte length representable as `u32`.
    ///
    /// Returns:
    /// Facts with a single module at index zero spanning the entire buffer.
    pub fn new(text: &str) -> Self {
        Self {
            newlines: text.match_indices('\n').map(|(i, _)| i as u32).collect(),
            units: vec![Unit {
                kind: "module",
                end: text.len() as u32,
                hash: digest(text.as_bytes()),
                ..Unit::default()
            }],
            ..Self::default()
        }
    }
    /// Give the declaration a stable local ID. Consecutive signatures of the
    /// same overload set belong to one unit. Other duplicates get the first
    /// free suffix starting at `#2`. Call [`Facts::finish`] after the last definition.
    ///
    /// Args:
    /// - `unit`: Declaration in source order with a name relative to this file.
    /// - `source`: Original decoded text. An invalid declaration range can panic.
    ///
    /// Returns:
    /// Index of the new unit or the existing slot for this overload set.
    pub fn define(&mut self, mut unit: Unit, source: &str) -> usize {
        // Implementations and overload signatures are adjacent in both languages.
        // Stubs with no implementation keep their final signature as the main unit.
        if let Some(previous) = self.units.last_mut()
            && previous.overload
            && previous.name == unit.name
        {
            let mut earlier = std::mem::take(previous);
            unit.overloads = std::mem::take(&mut earlier.overloads);
            unit.start = earlier.start;
            unit.overloads.push(earlier);
            *previous = unit;
            return self.units.len() - 1;
        }
        unit.hash = digest(&source.as_bytes()[unit.start as usize..unit.end as usize]);
        if self.units.iter().any(|u| u.name == unit.name) {
            let base = unit.name.clone();
            let mut i = 2;
            while self.units.iter().any(|u| u.name == unit.name) {
                unit.name = format!("{base}#{i}");
                i += 1;
            }
        }
        self.units.push(unit);
        self.units.len() - 1
    }
    /// Record an import that can affect name lookup. Repeating the same
    /// destination is harmless. Conflicting paths clear the unique binding
    /// and retain alternatives for reverse lookups.
    ///
    /// Args:
    /// - `key`: Scoped name introduced by the import.
    /// - `dest`: Raw destination before linking this file into a view.
    pub fn alias(&mut self, key: String, dest: String) {
        let prior = self
            .imports
            .entry(key.clone())
            .or_insert_with(|| dest.clone());
        if *prior != dest {
            let all = self.alternatives.entry(key).or_default();
            if !prior.is_empty() {
                all.push(std::mem::take(prior));
            }
            if !all.contains(&dest) {
                all.push(dest);
            }
        }
    }
    /// Remember a value alias without deciding which branch assigned it.
    /// Keep the first occurrence of each destination for later resolution.
    ///
    /// Args:
    /// - `name`: New name in its file-relative scope.
    /// - `source`: Spelling of the value or type being aliased in that scope.
    pub fn alias_value(&mut self, name: String, source: String) {
        let entries = self.value_aliases.entry(name).or_default();
        if !entries.contains(&source) {
            entries.push(source);
        }
    }

    /// Retain a possible narrowing for the whole unit. A guard alone can't
    /// exclude uses elsewhere in the same unit.
    ///
    /// Args:
    /// - `owner`: Index of the affected review unit.
    /// - `operand`: Expression tested by the guard.
    /// - `ty`: Type spelling selected by this branch.
    pub fn guard(&mut self, owner: usize, operand: &str, ty: &str) {
        self.guards
            .entry((owner, operand.into()))
            .or_default()
            .push(ty.into());
    }

    /// Add evidence for a variable or field, keeping each distinct possibility once.
    ///
    /// Args:
    /// - `key`: Scoped name of the variable or field.
    /// - `value`: Type, deferred expression prefixed by `=`, or `?` for unknown.
    pub fn bind(&mut self, key: String, value: String) {
        let types = self.types.entry(key).or_default();
        if !types.contains(&value) {
            types.push(value);
        }
    }
    /// Register one possible use so reverse lookups can find it by its final
    /// spelling or source filename. The owner supplies the initial lookup scope. Adapters can
    /// refine the scope and access form on the appended site.
    ///
    /// Args:
    /// - `owner`: Index of the review unit responsible for the use.
    /// - `start`: First byte of the evidence in decoded source.
    /// - `end`: First byte after the evidence.
    /// - `kind`: Operation represented by this site, such as `call` or `read`.
    /// - `expr`: Expression used for lookup.
    /// - `args`: Arguments or operation-specific evidence as described on [Site].
    pub fn site(
        &mut self,
        owner: usize,
        start: u32,
        end: u32,
        kind: SiteKind,
        expr: &str,
        args: Vec<String>,
    ) {
        self.uses
            .entry(
                if matches!(kind, SiteKind::SourcePath | SiteKind::Include) {
                    expr.rsplit('/').next().unwrap_or(expr).into()
                } else {
                    resolve::last(expr).into()
                },
            )
            .or_default()
            .push(self.sites.len() as u32);
        self.sites.push(Site {
            owner,
            scope: Scope::Unit(owner as u32),
            access: Access::Unspecified,
            start,
            end,
            kind,
            expr: expr.into(),
            args: args.into_iter().map(CompactString::from).collect(),
            qualifier: None,
        });
    }
    /// Give a nested expression its own bindings without creating a review unit.
    ///
    /// Args:
    /// - `parent`: Lexical name containing the expression.
    ///
    /// Returns:
    /// Fresh index valid in these facts. Numbering follows syntax order so
    /// whitespace edits don't rename every local and invalidate lookup tables.
    pub fn local_scope(&mut self, parent: &str) -> Scope {
        let index = self.local_scopes.len();
        self.local_scopes
            .push(join(parent, &format!("<local@{index}>")));
        Scope::Local(index as u32)
    }

    /// Look up the local prefix for name resolution.
    ///
    /// Args:
    /// - `scope`: Scope allocated in this file. An invalid index panics.
    ///
    /// Returns:
    /// The unit's name or the expression scope's synthetic name.
    pub fn scope_name(&self, scope: Scope) -> &str {
        match scope {
            Scope::Unit(i) => &self.units[i as usize].name,
            Scope::Local(i) => &self.local_scopes[i as usize],
        }
    }

    /// Keep current word hits after a parse failure so a broken edit can't
    /// silently reuse an earlier file's exclusions.
    ///
    /// Args:
    /// - `text`: Current text, possibly decoded with replacement characters.
    /// - `reason`: Explanation of the failure to report as a coverage gap.
    ///
    /// Returns:
    /// A module with the gap and `text` sites for alphanumeric or underscore runs.
    pub fn broken(text: &str, reason: String) -> Self {
        let mut f = Self::new(text);
        f.gaps.push(reason);
        for word in text
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|s| !s.is_empty())
        {
            let pos = (word.as_ptr() as usize - text.as_ptr() as usize) as u32;
            f.site(
                0,
                pos,
                pos + word.len() as u32,
                SiteKind::Text,
                word,
                vec![],
            );
        }
        f
    }
}
