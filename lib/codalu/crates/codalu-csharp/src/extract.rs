//! Walk one C# file and record its units, uses, imports and types.
//!
//! The walk visits every node. A kind of node without a rule of its own is passed through to
//! its children, so that a call inside it is never lost.

mod text;

use crate::{branches, library};
use codalu_core::{
    Access, CallShape, Facts, FunctionLiteral, LocalKind, Scope, Scoping, SiteKind, Unit,
    Visibility, join,
};
use codalu_tree::{Node, field, named, of_kind, with_tree};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use text::{class_name, is_constant, operator, type_arguments};

/// Extract the facts of one C# file.
///
/// Args:
/// - `source`: Decoded source without a byte order mark, shorter than 4 GiB.
///
/// Returns:
/// The file's facts. For a file with a syntax error, or one that nests too deeply,
/// [`Facts::broken`] with the reason. The namespace is known in the first case. The words of a
/// branch of `#if` that cannot be parsed are possible uses of the unit around it.
pub fn extract(source: &str) -> Facts {
    let read = branches::read(source);
    let language = tree_sitter_c_sharp::LANGUAGE.into();
    let facts = with_tree(&language, &read.text, |root, problem| {
        let mut walk = Walk {
            source,
            blanked: read.blanked,
            f: Facts::new(source),
            scoping: Scoping {
                package: String::new(),
                inner_packages: BTreeSet::new(),
                shared_imports: vec![],
                companions: BTreeMap::new(),
                delegates: BTreeMap::new(),
                generated: BTreeMap::new(),
                literals: BTreeMap::new(),
                library: library::call,
                library_property: library::property,
                function_type: library::function_type,
                implicit_package: library::implicit_package,
                supertypes: library::supertypes,
                is_final: library::is_final,
                is_platform_type: library::is_platform_type,
                separate_names: false,
                nearest_call: true,
            },
            namespace: String::new(),
            space: String::new(),
            owner: 0,
            scope: Scope::Unit(0),
            in_class: false,
            returns: String::new(),
            created: HashMap::new(),
            literals: HashMap::new(),
        };
        let mut spaces = vec![];
        walk.spaces(root, "", &mut spaces);
        walk.scoping.package = common_prefix(&spaces);
        if let Some(problem) = problem {
            let line = source[..problem.offset as usize].matches('\n').count() + 1;
            let mut facts = Facts::broken(source, format!("{} at line {line}", problem.message));
            facts.scoping = Some(walk.scoping);
            return facts;
        }
        walk.file(root);
        for range in read.unread {
            walk.unread(range.start, range.end);
        }
        walk.f.scoping = Some(walk.scoping);
        walk.f.finish(source)
    });
    facts.unwrap_or_else(|problem| Facts::broken(source, problem.message))
}

/// Find the namespace that all namespaces of a file are in.
///
/// Args:
/// - `spaces`: Full names; an empty one for declarations outside every namespace.
///
/// Returns:
/// The longest common beginning, cut at a dot.
fn common_prefix(spaces: &[String]) -> String {
    let mut parts: Vec<&str> = spaces
        .first()
        .map_or_else(Vec::new, |s| s.split('.').collect());
    for space in spaces {
        let same = parts
            .iter()
            .zip(space.split('.'))
            .take_while(|(a, b)| **a == *b);
        let count = same.count();
        parts.truncate(count);
    }
    parts.join(".")
}

/// A parameter of a method, a constructor or a lambda.
struct Parameter<'t> {
    /// The node, for its attributes. `None` for the last one with `params`, which has none.
    node: Option<Node<'t>>,
    /// Name.
    name: String,
    /// Normalized type, `var` without one. For `params T[]` the type of one item.
    ty: String,
    /// True for `params`.
    variadic: bool,
    /// Default value.
    value: Option<Node<'t>>,
    /// True for the `this` of an extension method.
    is_receiver: bool,
}

/// State of the walk along one file.
struct Walk<'t> {
    /// The file's text.
    source: &'t str,
    /// Beginnings of the lines with a directive (`#if`, `#else`, `#pragma` and the like) that were
    /// blanked out for the parser.
    blanked: Vec<usize>,
    /// Facts found so far.
    f: Facts,
    /// Names and members of the file for lookups across files.
    scoping: Scoping,
    /// Full name of the namespace around the place.
    namespace: String,
    /// The same relative to [`Scoping::package`].
    space: String,
    /// Index of the unit that the uses belong to.
    owner: usize,
    /// Scope in which names are looked up.
    scope: Scope,
    /// True while the direct members of a class are visited.
    in_class: bool,
    /// Declared result of the function around the place, empty in a lambda.
    returns: String,
    /// What each `new(...)` without a type builds: a class, or an expression that ends in `.new`
    /// and has the type.
    created: HashMap<usize, String>,
    /// Scope names of the lambdas visited.
    literals: HashMap<usize, String>,
}

impl<'t> Walk<'t> {
    /// Name something inside the current scope.
    ///
    /// Args:
    /// - `name`: Bare name.
    ///
    /// Returns:
    /// File-local name.
    fn name(&self, name: &str) -> String {
        let scope = self.f.scope_name(self.scope);
        join(if scope.is_empty() { &self.space } else { scope }, name)
    }

    /// Record a use in the current unit and scope.
    ///
    /// Args:
    /// - `node`: Place of the use.
    /// - `kind`: What the use does.
    /// - `expr`: Normalized expression, or nothing to record if it is empty.
    /// - `args`: Normalized arguments.
    fn site(&mut self, node: Node, kind: SiteKind, expr: &str, args: Vec<String>) {
        if expr.is_empty() {
            return;
        }
        let (start, end) = (node.start_byte() as u32, node.end_byte() as u32);
        self.f.site(self.owner, start, end, kind, expr, args);
        self.f.sites.last_mut().unwrap().scope = self.scope;
    }

    /// Check whether a blanked line of a directive begins in a node, so that branches of `#if` may
    /// begin or end there. Other directives such as `#pragma` count too.
    ///
    /// Args:
    /// - `node`: A list of parameters or arguments.
    ///
    /// Returns:
    /// True if there is one. The list may then be longer than each compiled version of it.
    fn has_branches(&self, node: Node) -> bool {
        let next = self.blanked.partition_point(|at| *at < node.start_byte());
        self.blanked
            .get(next)
            .is_some_and(|at| *at < node.end_byte())
    }

    /// Read which code can name a member.
    ///
    /// Args:
    /// - `node`: Declaration of a method, property or constructor.
    ///
    /// Returns:
    /// What its modifiers say. Without one a member of a class is private, and a member of an
    /// interface or a function outside a class is not.
    fn visibility(&self, node: Node) -> Visibility {
        let is_explicit = of_kind(node, "explicit_interface_specifier").next();
        let class = node.parent().and_then(|body| body.parent());
        let in_interface = class.is_some_and(|class| class.kind() == "interface_declaration");
        if is_explicit.is_some() {
            Visibility::Interface
        } else if self.has(node, "public") {
            Visibility::Anywhere
        } else if self.has(node, "protected") {
            if self.has(node, "internal") {
                Visibility::PackageOrSubclasses
            } else {
                Visibility::Subclasses
            }
        } else if self.has(node, "internal") {
            Visibility::Package
        } else if self.in_class && (!in_interface || self.has(node, "private")) {
            Visibility::Class
        } else {
            Visibility::Anywhere
        }
    }

    /// Check whether no class can override or implement anything with a member.
    ///
    /// Args:
    /// - `node`: Declaration of a method or property.
    ///
    /// Returns:
    /// True for a static or private one. Subclasses in the project see `private protected`.
    fn is_fixed(&self, node: Node) -> bool {
        self.has(node, "static") || self.has(node, "private") && !self.has(node, "protected")
    }

    /// Record a use of a type by its name.
    ///
    /// Args:
    /// - `node`: Place of the use.
    /// - `kind`: What the use does.
    /// - `ty`: Normalized type. The number of its arguments is a part of the name in C#.
    /// - `args`: Normalized arguments.
    fn type_site(&mut self, node: Node, kind: SiteKind, ty: &str, args: Vec<String>) {
        let before = self.f.sites.len();
        self.site(node, kind, class_name(ty), args);
        if self.f.sites.len() > before {
            let site = self.f.sites.last_mut().unwrap();
            site.access = Access::Path;
            site.qualifier = Some(type_arguments(ty).to_string().into());
        }
    }

    /// Do something in another scope, and come back.
    ///
    /// Args:
    /// - `scope`: The scope to be in meanwhile.
    /// - `owner`: Unit the uses belong to meanwhile.
    /// - `then`: What to do.
    fn within(&mut self, scope: Scope, owner: usize, then: impl FnOnce(&mut Self)) {
        let before = (self.scope, self.owner, self.in_class);
        (self.scope, self.owner, self.in_class) = (scope, owner, false);
        then(self);
        (self.scope, self.owner, self.in_class) = before;
    }

    /// Do something in a new block that keeps its names to itself.
    ///
    /// Args:
    /// - `label`: What the block is.
    /// - `then`: What to do in it.
    fn block(&mut self, label: &str, then: impl FnOnce(&mut Self)) {
        let around = self.name("");
        let scope = self.f.local_scope(&around, label, LocalKind::Block);
        self.within(scope, self.owner, then);
    }

    /// Visit all children of a node.
    ///
    /// Args:
    /// - `node`: The node.
    fn children(&mut self, node: Node<'t>) {
        for child in named(node) {
            self.visit(child);
        }
    }

    /// Visit a part of a node if it is there.
    ///
    /// Args:
    /// - `node`: The node.
    /// - `name`: Field name of the part.
    fn part(&mut self, node: Node<'t>, name: &str) {
        if let Some(part) = field(node, name) {
            self.visit(part);
        }
    }

    // ---- the file ----

    /// List the namespaces in which a file declares something.
    ///
    /// Args:
    /// - `node`: The file, or a namespace.
    /// - `around`: Full name of the namespace around it.
    /// - `found`: List to extend.
    fn spaces(&self, node: Node<'t>, around: &str, found: &mut Vec<String>) {
        for child in named(node) {
            match child.kind() {
                "namespace_declaration" | "file_scoped_namespace_declaration" => {
                    let name = field(child, "name").map_or_else(String::new, |n| self.ty(n));
                    let name = join(around, &name);
                    match field(child, "body") {
                        Some(body) => self.spaces(body, &name, found),
                        // Everything after `namespace A;` is in it.
                        None => found.push(name),
                    }
                }
                kind if kind.ends_with("_declaration") && !found.iter().any(|s| s == around) => {
                    found.push(around.to_owned());
                }
                _ => {}
            }
        }
    }

    /// Visit a file or the body of a namespace. The statements of a program without a class are
    /// in a block of their own.
    ///
    /// Args:
    /// - `node`: `compilation_unit`, `declaration_list` or a namespace.
    fn file(&mut self, node: Node<'t>) {
        let mut statements = vec![];
        for child in named(node) {
            match child.kind() {
                "global_statement" => statements.push(child),
                "namespace_declaration" | "file_scoped_namespace_declaration" => {
                    self.namespace(child);
                }
                kind if kind.starts_with("preproc_") => {}
                _ => self.visit(child),
            }
        }
        if !statements.is_empty() {
            self.block("program", |walk| {
                for statement in statements {
                    walk.children(statement);
                }
            });
        }
    }

    /// Visit a namespace.
    ///
    /// Args:
    /// - `node`: `namespace_declaration` or `file_scoped_namespace_declaration`.
    fn namespace(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return self.file(node);
        };
        let before = (self.namespace.clone(), self.space.clone());
        self.namespace = join(&before.0, &self.ty(name));
        let inner = self.namespace.strip_prefix(self.scoping.package.as_str());
        self.space = inner
            .map_or("", |rest| rest.trim_start_matches('.'))
            .to_owned();
        let mut prefix = self.space.as_str();
        while !prefix.is_empty() {
            self.scoping.inner_packages.insert(prefix.to_owned());
            prefix = prefix.rsplit_once('.').map_or("", |(outer, _)| outer);
        }
        self.file(field(node, "body").unwrap_or(node));
        (self.namespace, self.space) = before;
    }

    /// Record the words of a part of the file that was not parsed.
    ///
    /// Args:
    /// - `start`: First byte of the part.
    /// - `end`: Byte after it.
    fn unread(&mut self, start: usize, end: usize) {
        let around = self.f.units.iter().enumerate();
        let inside = around.filter(|(_, u)| u.start as usize <= start && end <= u.end as usize);
        let owner = inside
            .min_by_key(|(_, u)| u.end - u.start)
            .map_or(0, |(i, _)| i);
        let text = &self.source[start..end];
        let mut at = 0;
        let is_word = |c: char| c.is_alphanumeric() || c == '_';
        while let Some(found) = text[at..].find(is_word) {
            let from = at + found;
            let to = text[from..]
                .find(|c| !is_word(c))
                .map_or(text.len(), |n| from + n);
            let word = &text[from..to];
            if !word.starts_with(|c: char| c.is_ascii_digit()) {
                let (from, to) = ((start + from) as u32, (start + to) as u32);
                self.f.site(owner, from, to, SiteKind::Text, word, vec![]);
            }
            at = to;
        }
    }

    /// Visit one node by its kind.
    ///
    /// Args:
    /// - `node`: Any node of the tree.
    fn visit(&mut self, node: Node<'t>) {
        match node.kind() {
            "using_directive" => self.import(node),
            "class_declaration"
            | "struct_declaration"
            | "record_declaration"
            | "interface_declaration"
            | "enum_declaration"
            | "union_declaration" => self.class(node),
            "delegate_declaration" => self.delegate(node),
            "method_declaration" | "local_function_statement" => self.method(node),
            "operator_declaration" | "conversion_operator_declaration" => self.operator(node),
            "constructor_declaration" => self.constructor(node),
            "destructor_declaration" => self.finalizer(node),
            "property_declaration" | "indexer_declaration" | "event_declaration" => {
                self.property(node);
            }
            "extension_declaration" => self.extension(node),
            "field_declaration" | "event_field_declaration" => {
                self.attributes(node, self.owner);
                for list in of_kind(node, "variable_declaration") {
                    self.fields(list);
                }
            }
            "local_declaration_statement" => self.local_variables(node),
            "variable_declaration" => self.variables(node, None),
            "attribute" => self.attribute(node),
            "invocation_expression" => self.call(node),
            "object_creation_expression" => self.creation(node),
            "implicit_object_creation_expression" => self.untyped_creation(node, "?"),
            "anonymous_object_creation_expression" => self.anonymous_object(node),
            "lambda_expression" | "anonymous_method_expression" => {
                self.lambda(node, "lambda", "", vec![], "");
            }
            "identifier" | "generic_name" => {
                let expr = self.bare(node);
                self.site(node, SiteKind::Read, &expr, vec![]);
            }
            "member_access_expression" | "member_binding_expression" => {
                self.receiver(node);
                let expr = self.member(node);
                self.site(node, SiteKind::Read, &expr, vec![]);
            }
            "element_access_expression" | "element_binding_expression" => self.element(node),
            "assignment_expression" => self.assignment(node),
            "binary_expression" => self.binary(node),
            "prefix_unary_expression" | "postfix_unary_expression" | "unary_expression" => {
                self.unary(node);
            }
            "cast_expression" => {
                let ty = field(node, "type").map_or_else(String::new, |ty| self.ty(ty));
                if let Some(value) = field(node, "value") {
                    self.value_given(value, &ty);
                }
            }
            "is_expression" | "as_expression" => {
                self.part(node, "left");
                if let Some(ty) = field(node, "right") {
                    self.class_use(ty);
                }
            }
            "is_pattern_expression" => {
                self.part(node, "expression");
                let subject = field(node, "expression");
                let subject = subject.map_or_else(|| "?".into(), |value| self.value(value));
                if let Some(pattern) = field(node, "pattern") {
                    self.pattern(pattern, &subject);
                }
            }
            "typeof_expression" => {
                if let Some(ty) = field(node, "type") {
                    self.class_use(ty);
                }
            }
            "with_expression" => self.with_expression(node),
            "query_expression" => self.block("query", |walk| walk.query(node)),
            "declaration_expression" => self.declared(node, "?"),
            "if_statement" => {
                self.part(node, "condition");
                for (name, label) in [("consequence", "then"), ("alternative", "else")] {
                    if let Some(branch) = field(node, name) {
                        self.block(label, |walk| walk.statement(branch));
                    }
                }
            }
            "foreach_statement" => self.for_each(node),
            "for_statement" | "fixed_statement" => {
                self.block("for", |walk| walk.children(node));
            }
            "while_statement" | "do_statement" => {
                self.part(node, "condition");
                if let Some(body) = field(node, "body") {
                    self.block("while", |walk| walk.statement(body));
                }
            }
            "using_statement" => self.using(node),
            "try_statement" => {
                if let Some(body) = field(node, "body") {
                    self.block("try", |walk| walk.children(body));
                }
                for part in named(node).filter(|part| part.kind().ends_with("_clause")) {
                    self.visit(part);
                }
            }
            "catch_clause" => self.block("catch", |walk| {
                for part in named(node) {
                    if part.kind() == "catch_declaration" {
                        if let (Some(name), Some(ty)) = (field(part, "name"), field(part, "type")) {
                            walk.variable(name, &walk.ty(ty), "?");
                        }
                    } else {
                        walk.statement(part);
                    }
                }
            }),
            "finally_clause" => self.block("finally", |walk| walk.children(node)),
            "block" => self.block("block", |walk| walk.children(node)),
            "switch_statement" => self.switch(node, field(node, "value"), None),
            "switch_expression" => self.value_given(node, ""),
            "return_statement" | "arrow_expression_clause" => {
                if let Some(value) = named(node).next() {
                    let expected = self.returns.clone();
                    self.value_given(value, &expected);
                }
            }
            kind if kind.contains("string_literal") => self.string(node),
            // A type names a class and does not run it.
            "extern_alias_directive"
            | "base_list"
            | "type_parameter_list"
            | "type_parameter_constraints_clause"
            | "type_argument_list"
            | "parameter_list"
            | "bracketed_parameter_list"
            | "explicit_interface_specifier"
            | "goto_statement"
            | "break_statement"
            | "continue_statement"
            | "default_expression"
            | "sizeof_expression"
            | "predefined_type"
            | "qualified_name"
            | "alias_qualified_name"
            | "modifier"
            | "this"
            | "base" => {}
            "array_type" => {
                // `new Item[store.Count]` reads the property.
                for size in of_kind(node, "array_rank_specifier") {
                    self.children(size);
                }
            }
            kind if kind.ends_with("_type") || kind.starts_with("preproc_") => {}
            "labeled_statement" => {
                if let Some(statement) = named(node).last() {
                    self.visit(statement);
                }
            }
            _ => self.children(node),
        }
    }

    /// Visit the body of a branch or loop, which has a scope already.
    ///
    /// Args:
    /// - `node`: A block or a single statement.
    fn statement(&mut self, node: Node<'t>) {
        if node.kind() == "block" {
            self.children(node);
        } else {
            self.visit(node);
        }
    }

    // ---- declarations ----

    /// Record a `using` directive.
    ///
    /// `using A.B;` opens a namespace and `using static A.B;` a class, which are the same for the
    /// lookup. `using X = A.B;` gives a type or a namespace another name.
    ///
    /// Args:
    /// - `node`: `using_directive`.
    fn import(&mut self, node: Node<'t>) {
        let alias = field(node, "name");
        let Some(target) = named(node).filter(|part| Some(*part) != alias).last() else {
            return;
        };
        let path = self.ty(target);
        if let Some(alias) = alias {
            let alias = self.text(alias).to_owned();
            self.f.alias(alias, class_name(&path).to_owned());
            self.site(node, SiteKind::Alias, class_name(&path), vec![]);
            return;
        }
        let all = format!("{path}.*");
        if self.has_token(node, "global") {
            self.scoping.shared_imports.push(all.clone());
        }
        self.f.alias("*".into(), all.clone());
        self.site(node, SiteKind::Import, &all, vec![]);
    }

    /// Check whether a node has a keyword among its children.
    ///
    /// Args:
    /// - `node`: The node.
    /// - `word`: The keyword.
    ///
    /// Returns:
    /// True if it is written directly in the node.
    fn has_token(&self, node: Node<'t>, word: &str) -> bool {
        let mut cursor = node.walk();
        node.children(&mut cursor).any(|part| part.kind() == word)
    }

    /// Check whether a declaration has a modifier.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `word`: The keyword.
    ///
    /// Returns:
    /// True if it is written.
    fn has(&self, node: Node<'t>, word: &str) -> bool {
        of_kind(node, "modifier").any(|modifier| self.text(modifier) == word)
    }

    /// Add a unit.
    ///
    /// Args:
    /// - `node`: The declaration. The documentation before it is taken in.
    /// - `name`: File-local name.
    /// - `kind`: Kind of unit.
    /// - `body`: First node that is no longer part of the signature.
    ///
    /// Returns:
    /// Index of the unit.
    fn declare(
        &mut self,
        node: Node<'t>,
        name: String,
        kind: &'static str,
        body: Option<Node<'t>>,
    ) -> usize {
        let mut start = node.start_byte();
        let mut before = node.prev_sibling();
        let is_comment = |node: &Node| matches!(node.kind(), "comment" | "documentation_comment");
        while let Some(comment) = before.filter(is_comment) {
            let text = self.text(comment);
            if text.starts_with("/**") && start == node.start_byte() {
                start = comment.start_byte();
                break;
            }
            if !text.starts_with("///") {
                break;
            }
            start = comment.start_byte();
            before = comment.prev_sibling();
        }
        let end = body.map_or(node.end_byte(), |body| body.start_byte());
        let signature = self.source[node.start_byte()..end].trim();
        let signature = signature.trim_end_matches([';', '=']).trim_end();
        let unit = Unit {
            name,
            kind,
            start: start as u32,
            end: node.end_byte() as u32,
            signature: signature.to_owned(),
            doc: text::documentation(self.source[start..node.start_byte()].trim()),
            ..Unit::default()
        };
        self.f.define(unit, self.source)
    }

    /// Visit the attributes of a declaration as uses that belong to its unit.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `unit`: Its unit.
    fn attributes(&mut self, node: Node<'t>, unit: usize) {
        for list in of_kind(node, "attribute_list") {
            self.within(self.scope, unit, |walk| walk.children(list));
        }
    }

    /// Record an attribute, which builds an object of its class.
    ///
    /// `[Mark]` names the class `MarkAttribute` or `Mark`. Both are recorded, because only the
    /// other files say which one there is.
    ///
    /// Args:
    /// - `node`: `attribute`.
    fn attribute(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return;
        };
        let written = class_name(&self.ty(name)).to_owned();
        let mut names = vec![written.clone()];
        if !written.ends_with("Attribute") {
            names.push(format!("{written}Attribute"));
        }
        let arguments: Vec<Node<'t>> = of_kind(node, "attribute_argument_list")
            .flat_map(named)
            .collect();
        let is_property = |argument: &Node<'t>| self.has_token(*argument, "=");
        let (properties, given): (Vec<Node<'t>>, Vec<Node<'t>>) =
            arguments.into_iter().partition(is_property);
        let args: Vec<String> = given
            .iter()
            .map(|argument| self.value_of(*argument))
            .collect();
        for class in names {
            self.type_site(node, SiteKind::Decorate, &class, args.clone());
            for property in &properties {
                let name = field(*property, "name").map_or("?", |name| self.text(name));
                let expr = format!("as[{class}].{name}");
                self.site(*property, SiteKind::Write, &expr, vec![]);
            }
        }
        for argument in properties.into_iter().chain(given) {
            if let Some(value) = self.expression(argument) {
                self.visit(value);
            }
        }
    }

    /// Record the bounds of type parameters in a scope.
    ///
    /// Args:
    /// - `node`: Declaration that can have type parameters.
    /// - `scope`: File-local name of the scope that sees them.
    fn type_parameters(&mut self, node: Node<'t>, scope: &str) {
        let mut bounds: BTreeMap<&str, Vec<String>> = BTreeMap::new();
        for parameter in of_kind(node, "type_parameter_list").flat_map(named) {
            if let Some(name) = field(parameter, "name") {
                bounds.insert(self.text(name), vec![]);
            }
        }
        for clause in of_kind(node, "type_parameter_constraints_clause") {
            let Some(name) = of_kind(clause, "identifier").next() else {
                continue;
            };
            for constraint in of_kind(clause, "type_parameter_constraint") {
                if let Some(ty) = field(constraint, "type") {
                    bounds.entry(self.text(name)).or_default().push(self.ty(ty));
                }
            }
        }
        for (name, types) in bounds {
            let bound = if types.is_empty() {
                "?".into()
            } else {
                types.join("|")
            };
            self.f.type_bounds.insert(join(scope, name), bound);
        }
    }

    /// Read a parameter list.
    ///
    /// Args:
    /// - `list`: `parameter_list` or `bracketed_parameter_list`, if there is one.
    ///
    /// Returns:
    /// The parameters in order.
    fn parameters(&self, list: Option<Node<'t>>) -> Vec<Parameter<'t>> {
        let Some(list) = list else {
            return vec![];
        };
        let mut found: Vec<Parameter<'t>> = of_kind(list, "parameter")
            .filter_map(|node| {
                let name = field(node, "name")?;
                let ty = field(node, "type");
                let known = [Some(name.id()), ty.map(|ty| ty.id())];
                let value = named(node).find(|part| {
                    !known.contains(&Some(part.id()))
                        && !matches!(part.kind(), "attribute_list" | "modifier")
                });
                Some(Parameter {
                    node: Some(node),
                    name: self.text(name).to_owned(),
                    ty: ty.map_or_else(|| "var".into(), |ty| self.ty(ty)),
                    variadic: false,
                    value,
                    is_receiver: self.has(node, "this"),
                })
            })
            .collect();
        // The grammar has no node around `params T[] items`.
        if let (Some(name), Some(ty)) = (field(list, "name"), field(list, "type")) {
            let ty = self.ty(ty);
            let item = ty.strip_suffix("[]").map(str::to_owned);
            let item = item.unwrap_or_else(|| {
                let argument = ty
                    .split_once('[')
                    .and_then(|(_, rest)| rest.strip_suffix(']'));
                argument.unwrap_or("?").to_owned()
            });
            found.push(Parameter {
                node: None,
                name: self.text(name).to_owned(),
                ty: item,
                variadic: true,
                value: None,
                is_receiver: false,
            });
        }
        found
    }

    /// Store the parameters of a method or constructor in its unit and scope, and visit their
    /// attributes and default values.
    ///
    /// Args:
    /// - `list`: The parameter list, if there is one.
    /// - `unit`: The unit. The current scope has to be its own.
    fn take_parameters(&mut self, list: Option<Node<'t>>, unit: usize) {
        let mut parameters = self.parameters(list);
        let receiver = parameters.first().is_some_and(|p| p.is_receiver);
        if receiver {
            let first = parameters.remove(0);
            self.f.bind(self.name(&first.name), first.ty.clone());
            self.f.units[unit].declared.receiver = Some(first.ty);
        }
        let variadic = parameters.iter().any(|p| p.variadic);
        let required = parameters
            .iter()
            .filter(|p| !p.variadic && p.value.is_none());
        let is_open = list.is_some_and(|list| self.has_branches(list));
        self.f.units[unit].call_shape = (!is_open).then(|| CallShape {
            min_pos: required.count() as u32,
            max_pos: (!variadic).then_some(parameters.len() as u32),
            kw_names: parameters.iter().map(|p| p.name.clone()).collect(),
            ..CallShape::default()
        });
        for p in parameters {
            let ty = if p.variadic {
                format!("{}[]", p.ty)
            } else {
                p.ty.clone()
            };
            self.f.bind(self.name(&p.name), ty);
            if let Some(node) = p.node {
                self.attributes(node, unit);
            }
            if let Some(value) = p.value {
                self.value_given(value, &p.ty);
            }
            self.f.units[unit].params.push((p.name, p.ty));
        }
    }

    /// Record a class, struct, record, interface or enum with everything in it.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn class(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return self.children(node);
        };
        let kind = node.kind();
        let body = field(node, "body");
        let index = self.declare(node, self.name(self.text(name)), "class", body);
        let list = of_kind(node, "base_list").next();
        let mut bases = vec![];
        let mut built = None;
        for part in list.into_iter().flat_map(named) {
            match part.kind() {
                "argument_list" => built = Some(part),
                "primary_constructor_base_type" => {
                    bases.extend(field(part, "type").map(|ty| self.ty(ty)));
                    built = of_kind(part, "argument_list").next();
                }
                _ => bases.push(self.ty(part)),
            }
        }
        if kind == "enum_declaration" {
            // What the compiler adds, instead of the number type that can be written there.
            bases = vec!["System.Enum".into()];
        }
        let is_closed = ["sealed", "static"]
            .into_iter()
            .any(|word| self.has(node, word));
        let is_partial = self.has(node, "partial");
        let arity = of_kind(node, "type_parameter_list").flat_map(named).count();
        let is_struct = kind == "struct_declaration" || self.has_token(node, "struct");
        let is_open = !is_closed && !is_struct && kind != "enum_declaration";
        let unit = &mut self.f.units[index];
        unit.bases = bases;
        unit.is_static = self.in_class;
        unit.declared.is_interface = kind == "interface_declaration";
        unit.declared.is_partial = is_partial;
        unit.declared.arity = arity;
        unit.declared.open = is_open;
        let class = unit.name.clone();
        // The static members can be reached through the name of the class.
        self.scoping.companions.insert(class.clone(), class.clone());
        self.type_parameters(node, &class);
        let scope = Scope::Unit(index as u32);
        // An attribute of a class can name the classes in it.
        self.within(scope, index, |walk| walk.attributes(node, index));
        let header = of_kind(node, "parameter_list").next();
        let mut builder = index;
        if let Some(header) = header {
            builder = self.declare(header, join(&class, "constructor"), "method", None);
            self.within(Scope::Unit(builder as u32), builder, |walk| {
                walk.take_parameters(Some(header), builder);
            });
            // Every member of the class sees them. Those of a record are properties.
            for p in self.parameters(Some(header)) {
                let ty = if p.variadic {
                    format!("{}[]", p.ty)
                } else {
                    p.ty
                };
                self.f.bind(join(&class, &p.name), ty);
            }
            if kind == "record_declaration" {
                let source = self.f.units[builder].name.clone();
                let deconstruct = join(&class, "Deconstruct");
                self.scoping.generated.insert(deconstruct, source);
            }
        }
        let members: Vec<Node<'t>> = body.into_iter().flat_map(named).collect();
        let is_built = members
            .iter()
            .any(|m| m.kind() == "constructor_declaration" && !self.has(*m, "static"));
        let has_class = kind == "class_declaration" || kind == "record_declaration";
        if let Some(list) = list.filter(|_| has_class && (header.is_some() || !is_built)) {
            self.within(Scope::Unit(builder as u32), builder, |walk| {
                let args = walk.arguments(built);
                walk.construct(list, "super", args);
                walk.given_arguments(built, "");
            });
        }
        self.within(scope, index, |walk| {
            for member in members {
                walk.in_class = true;
                if member.kind() == "enum_member_declaration" {
                    walk.enum_member(member);
                } else {
                    walk.visit(member);
                }
            }
        });
    }

    /// Record a member of an enum, which is a constant of the enum's type.
    ///
    /// Args:
    /// - `node`: `enum_member_declaration`.
    fn enum_member(&mut self, node: Node<'t>) {
        let class = self.name("");
        let own = class.rsplit('.').next().unwrap_or(&class).to_owned();
        if let Some(name) = field(node, "name") {
            self.f.bind(self.name(self.text(name)), own);
        }
        self.attributes(node, self.owner);
        self.part(node, "value");
    }

    /// Record a call of a constructor that names no class: `base(1)`, `this(1)`, or none at all.
    ///
    /// Args:
    /// - `node`: Place of the call.
    /// - `callee`: `super` or `this`.
    /// - `args`: Normalized arguments.
    fn construct(&mut self, node: Node<'t>, callee: &str, args: Vec<String>) {
        self.site(node, SiteKind::Call, callee, args);
        self.f.sites.last_mut().unwrap().access = Access::New;
    }

    /// Record a delegate, which is a name for a type of functions.
    ///
    /// Args:
    /// - `node`: `delegate_declaration`.
    fn delegate(&mut self, node: Node<'t>) {
        let (Some(name), Some(result)) = (field(node, "name"), field(node, "type")) else {
            return;
        };
        let index = self.declare(node, self.name(self.text(name)), "alias", None);
        self.f.units[index].is_static = true;
        let list = field(node, "type_parameters");
        self.f.units[index].declared.arity = list.into_iter().flat_map(named).count();
        self.attributes(node, index);
        let name = self.f.units[index].name.clone();
        self.type_parameters(node, &name);
        let mut parts = vec![self.ty(result)];
        parts.extend(
            self.parameters(field(node, "parameters"))
                .into_iter()
                .map(|p| p.ty),
        );
        self.f
            .type_aliases
            .insert(name, format!("fun[{}]", parts.join(",")));
    }

    /// Record a method or a local function.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn method(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return self.children(node);
        };
        let name = self.text(name);
        let kind = if self.in_class { "method" } else { "function" };
        let returns = field(node, "returns").or(field(node, "type"));
        let returns = returns.map_or_else(|| "?".into(), |ty| self.ty(ty));
        let index = self.declare(node, self.name(name), kind, field(node, "body"));
        let count = self.parameters(field(node, "parameters")).len();
        let types = of_kind(node, "type_parameter_list").flat_map(named);
        let types = types.filter_map(|ty| field(ty, "name"));
        let types: Vec<&str> = types.map(|name| self.text(name)).collect();
        let parameters = self.parameters(field(node, "parameters"));
        let shows = |ty: &&str| {
            let mut words = parameters
                .iter()
                .flat_map(|p| p.ty.split(|c: char| !c.is_alphanumeric() && c != '_'));
            words.any(|word| word == *ty)
        };
        let needs_types = !types.iter().all(shows);
        let declared = &mut self.f.units[index].declared;
        declared.arity = types.len();
        declared.needs_types = needs_types;
        self.function(node, index, returns);
        let convention = match (name, count) {
            ("ToString" | "GetHashCode", 0) => true,
            // The receiver of an extension method is no parameter of the unit.
            ("Equals", 1) => {
                let parameter = self.f.units[index].params.first();
                parameter.is_some_and(|(_, ty)| ty == "object")
            }
            _ => false,
        };
        if convention {
            self.f.units[index].convention = Some(format!("convention.{name}"));
        }
    }

    /// Fill in the unit of a function: its modifiers, parameters, result and body.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `index`: Its unit.
    /// - `returns`: Normalized result type.
    fn function(&mut self, node: Node<'t>, index: usize, returns: String) {
        let body = field(node, "body");
        // `void IStore.Save()` implements the interface, whatever its types are called.
        let is_explicit = of_kind(node, "explicit_interface_specifier")
            .next()
            .is_some();
        let in_class = self.in_class;
        let is_extern = self.has(node, "extern");
        let is_fixed = self.is_fixed(node);
        let overrides = self.has(node, "override");
        let visibility = self.visibility(node);
        let unit = &mut self.f.units[index];
        unit.returns.clone_from(&returns);
        unit.declared.overrides = overrides;
        unit.declared.is_abstract = in_class && body.is_none() && !is_extern;
        unit.declared.is_fixed = in_class && is_fixed && !is_explicit;
        unit.declared.visibility = visibility;
        self.attributes(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            let scope = walk.name("");
            walk.type_parameters(node, &scope);
            walk.take_parameters(field(node, "parameters"), index);
            if let Some(body) = body {
                // What an `async` method returns is the content of its task.
                let result = if walk.has(node, "async") {
                    let inner = returns
                        .split_once('[')
                        .and_then(|(_, r)| r.strip_suffix(']'));
                    inner.unwrap_or("").to_owned()
                } else {
                    returns
                };
                walk.body(body, result);
            }
        });
    }

    /// Visit the body of a function.
    ///
    /// Args:
    /// - `node`: `block` or `arrow_expression_clause`.
    /// - `returns`: Normalized type of what it returns, empty if that is not known.
    fn body(&mut self, node: Node<'t>, returns: String) {
        let before = std::mem::replace(&mut self.returns, returns);
        self.statement(node);
        self.returns = before;
    }

    /// Record an operator or a conversion between types.
    ///
    /// Implicit and explicit conversions are both named `op_Implicit`. The places that convert a
    /// value do not name the operator, and a cast is not recorded as a use of it. So a conversion
    /// is a contract of the language and has no list of uses.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn operator(&mut self, node: Node<'t>) {
        let returns = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        let count = self.parameters(field(node, "parameters")).len();
        let name = if node.kind() == "conversion_operator_declaration" {
            "op_Implicit"
        } else {
            operator(self.sign(node), count).unwrap_or("op_Unknown")
        };
        let index = self.declare(node, self.name(name), "method", field(node, "body"));
        self.function(node, index, returns);
        if name == "op_Implicit" {
            self.f.units[index].convention = Some("convention.conversion".into());
        }
    }

    /// Record a finalizer, which the runtime calls.
    ///
    /// Args:
    /// - `node`: `destructor_declaration`.
    fn finalizer(&mut self, node: Node<'t>) {
        let index = self.declare(node, self.name("Finalize"), "method", field(node, "body"));
        self.function(node, index, "void".into());
        self.f.units[index].convention = Some("convention.Finalize".into());
    }

    /// Record a constructor and the one it calls first. A static one runs with the first use of
    /// the class, so it is a part of the class.
    ///
    /// Args:
    /// - `node`: `constructor_declaration`.
    fn constructor(&mut self, node: Node<'t>) {
        let body = field(node, "body");
        if self.has(node, "static") {
            if let Some(body) = body {
                self.block("static", |walk| walk.statement(body));
            }
            return;
        }
        let initializer = of_kind(node, "constructor_initializer").next();
        let class = node.parent().and_then(|body| body.parent());
        let has_base = class.is_some_and(|class| {
            class.kind() != "struct_declaration" && of_kind(class, "base_list").next().is_some()
        });
        let index = self.declare(node, self.name("constructor"), "method", body);
        self.f.units[index].declared.visibility = self.visibility(node);
        self.attributes(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.take_parameters(field(node, "parameters"), index);
            if let Some(initializer) = initializer {
                let list = of_kind(initializer, "argument_list").next();
                let callee = if walk.has_token(initializer, "this") {
                    "this"
                } else {
                    "super"
                };
                walk.construct(initializer, callee, walk.arguments(list));
                walk.given_arguments(list, "");
            } else if let Some(name) = field(node, "name").filter(|_| has_base) {
                walk.construct(name, "super", vec![]);
            }
            if let Some(body) = body {
                walk.body(body, String::new());
            }
        });
    }

    /// Record a property, an indexer or an event.
    ///
    /// It is a unit if it runs code when it is read or written, or if another class can supply
    /// it. A setter with code is a unit inside it, but that of an indexer is a part of the
    /// indexer. Every other property is a field.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn property(&mut self, node: Node<'t>) {
        let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        let is_indexer = node.kind() == "indexer_declaration";
        let name = match field(node, "name") {
            Some(name) => self.text(name),
            None => "Item",
        };
        let accessors: Vec<Node<'t>> = field(node, "accessors")
            .into_iter()
            .flat_map(|list| of_kind(list, "accessor_declaration"))
            .collect();
        let value = field(node, "value");
        let arrow = value.filter(|value| value.kind() == "arrow_expression_clause");
        let has_code = arrow.is_some() || accessors.iter().any(|a| field(*a, "body").is_some());
        let around = node.parent().and_then(|body| body.parent());
        let in_interface = around.is_some_and(|class| class.kind() == "interface_declaration");
        let is_explicit = of_kind(node, "explicit_interface_specifier")
            .next()
            .is_some();
        let has_words = ["abstract", "virtual", "override", "partial"]
            .into_iter()
            .any(|word| self.has(node, word));
        if !has_code && !in_interface && !is_explicit && !has_words && !is_indexer {
            self.attributes(node, self.owner);
            self.f.bind(self.name(name), ty.clone());
            if let Some(value) = value {
                self.block(name, |walk| walk.value_given(value, &ty));
            }
            return;
        }
        let kind = if is_indexer { "method" } else { "get" };
        let body = arrow.or(field(node, "accessors"));
        // A setter gets the next free number, also behind a second property of the name.
        let own_name = self.name(name);
        let index = self.declare(node, own_name.clone(), kind, body);
        let is_abstract = !has_code && (in_interface || self.has(node, "abstract"));
        let is_fixed = self.is_fixed(node);
        let overrides = self.has(node, "override");
        let visibility = self.visibility(node);
        let unit = &mut self.f.units[index];
        unit.returns.clone_from(&ty);
        unit.declared.is_abstract = is_abstract;
        unit.declared.is_fixed = is_fixed;
        unit.declared.overrides = overrides;
        unit.declared.visibility = visibility;
        self.attributes(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            if is_indexer {
                walk.take_parameters(field(node, "parameters"), index);
                // `x[1] = y` passes one value more.
                if let Some(shape) = &mut walk.f.units[index].call_shape {
                    shape.max_pos = shape.max_pos.map(|most| most + 1);
                }
            }
            if let Some(arrow) = arrow {
                walk.body(arrow, ty.clone());
            } else if let Some(value) = value {
                walk.value_given(value, &ty);
            }
            for accessor in accessors {
                walk.attributes(accessor, index);
                let Some(body) = field(accessor, "body") else {
                    continue;
                };
                let word = field(accessor, "name").map_or("get", |name| walk.text(name));
                if word == "get" || is_indexer {
                    walk.block(word, |walk| {
                        walk.f.bind(walk.name("value"), ty.clone());
                        walk.body(body, ty.clone());
                    });
                    continue;
                }
                let index = walk.declare(accessor, own_name.clone(), "set", Some(body));
                let setter = &mut walk.f.units[index];
                setter.declared.overrides = overrides;
                setter.declared.is_fixed = is_fixed;
                setter.declared.visibility = visibility;
                setter.params.push(("value".into(), ty.clone()));
                walk.within(Scope::Unit(index as u32), index, |walk| {
                    walk.f.bind(walk.name("value"), ty.clone());
                    walk.body(body, String::new());
                });
            }
        });
    }

    /// Visit an `extension(Store store) { }` block, whose members extend the type. The setter of a
    /// property is a unit of its own and extends it too.
    ///
    /// Args:
    /// - `node`: `extension_declaration`.
    fn extension(&mut self, node: Node<'t>) {
        let receiver = of_kind(node, "receiver_parameter").next();
        let ty = receiver.and_then(|receiver| field(receiver, "type"));
        let ty = ty.map_or_else(|| "?".into(), |ty| self.ty(ty));
        let name = receiver.and_then(|receiver| field(receiver, "name"));
        for member in of_kind(node, "extension_body").flat_map(named) {
            let first = self.f.units.len();
            self.in_class = true;
            self.visit(member);
            for index in first..self.f.units.len() {
                let unit = &mut self.f.units[index];
                if index > first && unit.kind != "set" {
                    // A function in the body of the member.
                    continue;
                }
                unit.declared.receiver = Some(ty.clone());
                let scope = unit.name.clone();
                self.type_parameters(node, &scope);
                if let Some(name) = name {
                    self.f.bind(join(&scope, self.text(name)), ty.clone());
                }
            }
        }
    }

    /// Record the fields of one declaration. They are no units.
    ///
    /// Args:
    /// - `node`: `variable_declaration`.
    fn fields(&mut self, node: Node<'t>) {
        let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        for declarator in of_kind(node, "variable_declarator") {
            let Some(name) = field(declarator, "name") else {
                continue;
            };
            let name = self.text(name);
            self.f.bind(self.name(name), ty.clone());
            if let Some(value) = self.expression(declarator) {
                self.block(name, |walk| walk.value_given(value, &ty));
            }
        }
    }

    /// Record a declaration of local variables. With `using` each is disposed of at the end.
    ///
    /// Args:
    /// - `node`: `local_declaration_statement`.
    fn local_variables(&mut self, node: Node<'t>) {
        let disposer = self.has_token(node, "using").then(|| self.disposer(node));
        for list in of_kind(node, "variable_declaration") {
            self.variables(list, disposer);
        }
    }

    /// Name the method that ends a `using`.
    ///
    /// Args:
    /// - `node`: The statement.
    ///
    /// Returns:
    /// `DisposeAsync` with `await`, else `Dispose`.
    fn disposer(&self, node: Node<'t>) -> &'static str {
        if self.has_token(node, "await") {
            "DisposeAsync"
        } else {
            "Dispose"
        }
    }

    /// Record the variables of one declaration.
    ///
    /// Args:
    /// - `node`: `variable_declaration`.
    /// - `disposer`: Method that is called on each at the end, if there is one.
    fn variables(&mut self, node: Node<'t>, disposer: Option<&str>) {
        let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        for declarator in of_kind(node, "variable_declarator") {
            let Some(name) = field(declarator, "name") else {
                continue;
            };
            let value = self.expression(declarator);
            if let Some(value) = value {
                self.value_given(value, &ty);
            }
            let given = value.map_or_else(|| "?".into(), |value| self.value(value));
            self.variable(name, &ty, &given);
            if let Some(disposer) = disposer {
                let call = join(self.text(name), disposer);
                self.site(declarator, SiteKind::Implicit, &call, vec![]);
            }
        }
    }

    /// Declare a local variable.
    ///
    /// If the scope has used the name already, for a member, the rest of the block becomes a
    /// scope of its own, because only the lines after the declaration see the variable.
    ///
    /// Args:
    /// - `name`: The name's node. `_` declares nothing.
    /// - `ty`: Normalized type, or `var`.
    /// - `value`: Normalized expression that gives the type of a `var`, in the current scope.
    fn variable(&mut self, name: Node<'t>, ty: &str, value: &str) {
        let name = self.text(name);
        if name == "_" {
            return;
        }
        let scope = self.name("");
        let ty = if ty == "var" {
            format!("={scope}\0{value}")
        } else {
            ty.to_owned()
        };
        let inside = |other: &str| {
            other
                .strip_prefix(&scope)
                .is_some_and(|rest| rest.is_empty() || rest.starts_with('.'))
        };
        let used = self.f.uses.get(name).is_some_and(|sites| {
            sites.iter().any(|&site| {
                let site = &self.f.sites[site as usize];
                site.expr == name && inside(self.f.scope_name(site.scope))
            })
        });
        if used {
            self.scope = self.f.local_scope(&scope, name, LocalKind::Block);
        }
        self.f.bind(self.name(name), ty);
    }

    /// Declare what a `declaration_expression` or the left side of a deconstruction names:
    /// `var x`, `Store s`, `var (a, b)`.
    ///
    /// Args:
    /// - `node`: The expression.
    /// - `value`: Normalized expression of the value that is taken.
    fn declared(&mut self, node: Node<'t>, value: &str) {
        if node.kind() == "tuple_expression" {
            for (i, argument) in of_kind(node, "argument").enumerate() {
                match self.expression(argument) {
                    Some(part)
                        if matches!(part.kind(), "declaration_expression" | "tuple_expression") =>
                    {
                        self.declared(part, &format!("{value}#{i}"));
                    }
                    Some(part) => self.write(part),
                    None => {}
                }
            }
            return;
        }
        let ty = field(node, "type").map_or_else(|| "var".into(), |ty| self.ty(ty));
        if let Some(name) = field(node, "name") {
            self.variable(name, &ty, value);
        }
        for names in of_kind(node, "parenthesized_variable_designation") {
            self.take_apart(names, value);
        }
    }

    /// Declare the variables of `(a, (b, c))`.
    ///
    /// Args:
    /// - `node`: `parenthesized_variable_designation`.
    /// - `value`: Normalized expression that is taken apart.
    fn take_apart(&mut self, node: Node<'t>, value: &str) {
        for (i, part) in named(node).enumerate() {
            let value = format!("{value}#{i}");
            match part.kind() {
                "identifier" => self.variable(part, "var", &value),
                "parenthesized_variable_designation" => self.take_apart(part, &value),
                _ => {}
            }
        }
    }

    // ---- statements ----

    /// Visit a loop over the items of a value.
    ///
    /// Args:
    /// - `node`: `foreach_statement`.
    fn for_each(&mut self, node: Node<'t>) {
        let Some(right) = field(node, "right") else {
            return self.children(node);
        };
        self.visit(right);
        let value = self.value(right);
        let is_async = self.has_token(node, "await");
        let start = if is_async {
            "GetAsyncEnumerator"
        } else {
            "GetEnumerator"
        };
        self.site(
            right,
            SiteKind::Implicit,
            &format!("{value}.{start}"),
            vec![],
        );
        self.block("for", |walk| {
            let item = format!("{value}#iter");
            if let Some(left) = field(node, "left") {
                match (left.kind(), field(node, "type")) {
                    ("declaration_expression" | "tuple_expression", _) => {
                        walk.declared(left, &item);
                    }
                    (_, Some(ty)) => walk.variable(left, &walk.ty(ty), &item),
                    _ => walk.write(left),
                }
            }
            if let Some(body) = field(node, "body") {
                walk.statement(body);
            }
        });
    }

    /// Visit a `using` with its block. What it opens is disposed of at the end.
    ///
    /// Args:
    /// - `node`: `using_statement`.
    fn using(&mut self, node: Node<'t>) {
        let disposer = self.disposer(node);
        let body = field(node, "body");
        self.block("using", |walk| {
            for part in named(node).filter(|part| Some(*part) != body) {
                if part.kind() == "variable_declaration" {
                    walk.variables(part, Some(disposer));
                } else {
                    walk.visit(part);
                    let call = join(&walk.value(part), disposer);
                    walk.site(part, SiteKind::Implicit, &call, vec![]);
                }
            }
            if let Some(body) = body {
                walk.statement(body);
            }
        });
    }

    /// Visit a `switch` of either form. Each case gets a scope.
    ///
    /// Args:
    /// - `node`: The statement or expression.
    /// - `value`: What is switched on.
    /// - `expected`: Declared type that the value of a switch expression is given to, empty
    ///   without one. `None` for the statement.
    fn switch(&mut self, node: Node<'t>, value: Option<Node<'t>>, expected: Option<&str>) {
        if let Some(value) = value {
            self.visit(value);
        }
        let subject = value.map_or_else(|| "?".into(), |value| self.value(value));
        let case = if expected.is_some() {
            "switch_expression_arm"
        } else {
            "switch_section"
        };
        let cases: Vec<Node<'t>> = match field(node, "body") {
            Some(body) => of_kind(body, case).collect(),
            None => of_kind(node, case).collect(),
        };
        for case in cases {
            self.block("case", |walk| {
                let parts: Vec<Node<'t>> = named(case).collect();
                let last = parts.len().saturating_sub(1);
                for (i, part) in parts.into_iter().enumerate() {
                    if part.kind().ends_with("_pattern") {
                        walk.pattern(part, &subject);
                    } else if let Some(expected) = expected.filter(|_| i == last) {
                        walk.value_given(part, expected);
                    } else {
                        walk.statement(part);
                    }
                }
            });
        }
    }

    /// Declare the variables of a pattern, and record the classes and properties it checks.
    ///
    /// Args:
    /// - `node`: Any pattern.
    /// - `subject`: Normalized expression of the value that is checked.
    fn pattern(&mut self, node: Node<'t>, subject: &str) {
        let ty = field(node, "type");
        match node.kind() {
            "constant_pattern" => {
                // `case Limit:` can also name a class.
                match named(node).next() {
                    Some(name)
                        if matches!(name.kind(), "identifier" | "member_access_expression") =>
                    {
                        self.visit(name);
                        self.class_use(name);
                    }
                    Some(value) => self.visit(value),
                    None => {}
                }
            }
            "declaration_pattern" | "type_pattern" | "var_pattern" | "recursive_pattern" => {
                if let Some(ty) = ty {
                    self.class_use(ty);
                }
                let known = ty.map(|ty| self.ty(ty)).filter(|ty| ty != "var");
                let value = known
                    .as_ref()
                    .map_or_else(|| subject.into(), |ty| format!("as[{ty}]"));
                for part in named(node) {
                    match part.kind() {
                        "parenthesized_variable_designation" => self.take_apart(part, &value),
                        "property_pattern_clause" => {
                            for subpattern in of_kind(part, "subpattern") {
                                self.subpattern(subpattern, &value);
                            }
                        }
                        "positional_pattern_clause" => {
                            for (i, subpattern) in of_kind(part, "subpattern").enumerate() {
                                if let Some(inner) = named(subpattern).last() {
                                    self.pattern(inner, &format!("{value}#{i}"));
                                }
                            }
                        }
                        _ => {}
                    }
                }
                if let Some(name) = field(node, "name") {
                    self.variable(name, known.as_deref().unwrap_or("var"), subject);
                }
            }
            "relational_pattern" => self.children(node),
            "list_pattern" => {
                for part in named(node).filter(|part| part.kind().ends_with("_pattern")) {
                    if part.kind() == "slice_pattern" {
                        // `.. var rest` is a part of the list.
                        self.pattern(part, subject);
                    } else {
                        self.pattern(part, &format!("{subject}[?]"));
                    }
                }
                if let Some(name) = field(node, "name") {
                    self.variable(name, "var", subject);
                }
            }
            _ => {
                for part in named(node) {
                    if part.kind().ends_with("_pattern") {
                        self.pattern(part, subject);
                    }
                }
            }
        }
    }

    /// Record the property that `{ Name: "x" }` checks, and visit the pattern for it.
    ///
    /// Args:
    /// - `node`: `subpattern`.
    /// - `subject`: Normalized expression of the value that has the property.
    fn subpattern(&mut self, node: Node<'t>, subject: &str) {
        let parts: Vec<Node<'t>> = named(node).collect();
        let [name, pattern] = parts.as_slice() else {
            return self.children(node);
        };
        let path = join(subject, &self.value(*name));
        self.site(*name, SiteKind::Read, &path, vec![]);
        self.pattern(*pattern, &path);
    }

    /// Visit a query: `from s in stores where s.IsOpen select s.Name`.
    ///
    /// Args:
    /// - `node`: `query_expression`. The current scope keeps its variables.
    fn query(&mut self, node: Node<'t>) {
        for clause in named(node) {
            match clause.kind() {
                "from_clause" | "join_clause" => {
                    let parts: Vec<Node<'t>> = named(clause).collect();
                    let known = [field(clause, "name"), field(clause, "type")];
                    let mut values = parts.into_iter().filter(|p| !known.contains(&Some(*p)));
                    let Some(source) = values.next() else {
                        continue;
                    };
                    self.visit(source);
                    let ty = known[1].map_or_else(|| "var".into(), |ty| self.ty(ty));
                    if let Some(name) = known[0] {
                        let item = format!("{}#iter", self.value(source));
                        self.variable(name, &ty, &item);
                    }
                    for value in values {
                        self.visit(value);
                    }
                }
                "let_clause" => {
                    let value = self.value_of(clause);
                    if let Some(inner) = self.expression(clause) {
                        self.visit(inner);
                    }
                    if let Some(name) = field(clause, "name") {
                        self.variable(name, "var", &value);
                    }
                }
                // `into group` names the results so far.
                "identifier" => self.variable(clause, "var", "?"),
                _ => self.children(clause),
            }
        }
    }

    // ---- expressions ----

    /// Visit a value that a declared type receives. A lambda learns its parameters from it, and
    /// `new()` its class.
    ///
    /// Args:
    /// - `node`: The expression.
    /// - `expected`: Declared type, empty or `var` without one.
    fn value_given(&mut self, node: Node<'t>, expected: &str) {
        match node.kind() {
            "lambda_expression" | "anonymous_method_expression" => {
                self.lambda(node, "lambda", "", vec![], expected);
            }
            "implicit_object_creation_expression" if !matches!(expected, "" | "var" | "?") => {
                self.untyped_creation(node, expected);
            }
            "parenthesized_expression" => {
                for inner in named(node) {
                    self.value_given(inner, expected);
                }
            }
            "conditional_expression" => {
                self.part(node, "condition");
                for branch in ["consequence", "alternative"] {
                    if let Some(branch) = field(node, branch) {
                        self.value_given(branch, expected);
                    }
                }
            }
            "switch_expression" => self.switch(node, named(node).next(), Some(expected)),
            "initializer_expression" | "collection_expression" => {
                let item = expected.strip_suffix("[]").map(str::to_owned).or_else(|| {
                    let argument = expected.split_once('[').map(|(_, rest)| rest);
                    argument
                        .and_then(|rest| rest.strip_suffix(']'))
                        .map(str::to_owned)
                });
                let item = item.unwrap_or_default();
                for element in named(node) {
                    let value = if element.kind().ends_with("_element") {
                        named(element)
                            .next()
                            .and_then(|e| named(e).next())
                            .or(Some(element))
                    } else {
                        Some(element)
                    };
                    if let Some(value) = value {
                        self.value_given(value, &item);
                    }
                }
            }
            _ => self.visit(node),
        }
    }

    /// Visit a lambda and record where it is used.
    ///
    /// Args:
    /// - `node`: `lambda_expression` or `anonymous_method_expression`.
    /// - `label`: Name for its scope.
    /// - `callee`: Call it is passed to, empty without one.
    /// - `args`: Normalized arguments of that call.
    /// - `expected`: Declared type it is given to.
    fn lambda(
        &mut self,
        node: Node<'t>,
        label: &str,
        callee: &str,
        args: Vec<String>,
        expected: &str,
    ) {
        let around = self.name("");
        let scope = self.f.local_scope(&around, label, LocalKind::Function);
        let body = field(node, "body").or_else(|| of_kind(node, "block").next());
        let Some(body) = body else {
            return;
        };
        let mut listed = vec![];
        let parameters: Vec<(String, String)> = match field(node, "parameters") {
            Some(list) if list.kind() == "parameter_list" => {
                listed = self.parameters(Some(list));
                listed
                    .iter()
                    .map(|p| (p.name.clone(), p.ty.clone()))
                    .collect()
            }
            Some(name) if name.is_named() => vec![(self.text(name).to_owned(), "var".into())],
            _ => vec![],
        };
        let own = self.f.scope_name(scope).to_owned();
        self.literals.insert(node.id(), own.clone());
        let literal = FunctionLiteral {
            callee: callee.into(),
            args,
            expected: if expected == "var" {
                String::new()
            } else {
                expected.into()
            },
            parameters: parameters.len(),
            result: "?".into(),
        };
        self.scoping.literals.insert(own.clone(), literal);
        self.within(scope, self.owner, |walk| {
            for (i, (name, ty)) in parameters.into_iter().enumerate() {
                let ty = if ty == "var" {
                    format!("={own}\0#{i}")
                } else {
                    ty
                };
                walk.f.bind(walk.name(&name), ty);
            }
            for p in listed {
                if let Some(node) = p.node {
                    walk.attributes(node, walk.owner);
                }
                if let Some(value) = p.value {
                    walk.value_given(value, &p.ty);
                }
            }
            walk.body(body, String::new());
            let result = if body.kind() == "block" {
                let mut values = vec![];
                walk.returned_values(body, &mut values);
                match values.as_slice() {
                    [] => "as[void]".into(),
                    [only] => only.clone(),
                    _ => format!("when[{}]", values.join(",")),
                }
            } else {
                walk.value(body)
            };
            walk.scoping.literals.get_mut(&own).unwrap().result = result;
        });
    }

    /// Collect what the `return` statements of a lambda's block give.
    ///
    /// Args:
    /// - `node`: The block or a part of it.
    /// - `values`: List to extend. A statement in a nested block adds `?`, because it can use
    ///   variables of that block.
    fn returned_values(&self, node: Node<'t>, values: &mut Vec<String>) {
        for part in named(node) {
            match part.kind() {
                "return_statement" => {
                    if let Some(value) = named(part).next() {
                        values.push(self.value(value));
                    }
                }
                "lambda_expression"
                | "anonymous_method_expression"
                | "local_function_statement" => {}
                _ => {
                    let mut nested = vec![];
                    self.returned_values(part, &mut nested);
                    if !nested.is_empty() {
                        values.push("?".into());
                    }
                }
            }
        }
    }

    /// Write a bare name without type arguments, and record the classes among those.
    ///
    /// Args:
    /// - `node`: `identifier` or `generic_name`.
    ///
    /// Returns:
    /// The name.
    fn bare(&mut self, node: Node<'t>) -> String {
        for argument in of_kind(node, "type_argument_list").flat_map(named) {
            self.class_use(argument);
        }
        class_name(&self.ty(node)).to_owned()
    }

    /// Write a member access without the type arguments of the member.
    ///
    /// Args:
    /// - `node`: `member_access_expression` or `member_binding_expression`.
    ///
    /// Returns:
    /// The normalized object, a dot and the name.
    fn member(&mut self, node: Node<'t>) -> String {
        let name = field(node, "name").map_or_else(|| "?".into(), |name| self.bare(name));
        let whole = self.value(node);
        // The value ends in the name, perhaps with type arguments.
        let object = match field(node, "name") {
            Some(name) => {
                let own = self.value(name);
                whole
                    .strip_suffix(own.as_str())
                    .map(|rest| rest.trim_end_matches('.').to_owned())
            }
            None => None,
        };
        join(&object.unwrap_or_else(|| "?".into()), &name)
    }

    /// Visit the value that a member is reached through.
    ///
    /// Args:
    /// - `node`: `member_access_expression`. A `member_binding_expression` has none of its own:
    ///   the `conditional_access_expression` around it visits the value.
    fn receiver(&mut self, node: Node<'t>) {
        let Some(object) = field(node, "expression") else {
            return;
        };
        if matches!(object.kind(), "identifier" | "generic_name") {
            let name = self.bare(object);
            let before = self.f.sites.len();
            self.site(object, SiteKind::Receiver, &name, vec![]);
            if object.kind() == "generic_name" && self.f.sites.len() > before {
                let count = type_arguments(&self.ty(object));
                self.f.sites.last_mut().unwrap().qualifier = Some(count.to_string().into());
            }
        } else {
            self.visit(object);
        }
    }

    /// Record a call and visit its receiver and arguments.
    ///
    /// Args:
    /// - `node`: `invocation_expression`.
    fn call(&mut self, node: Node<'t>) {
        let Some(function) = field(node, "function") else {
            return self.children(node);
        };
        let list = field(node, "arguments");
        // The receiver comes first, because its value names the lambdas inside it.
        let callee = match function.kind() {
            "identifier" | "generic_name" => self.bare(function),
            "member_access_expression" | "member_binding_expression" => {
                self.receiver(function);
                self.member(function)
            }
            _ => {
                self.visit(function);
                self.value(function)
            }
        };
        if callee == "nameof" {
            for argument in list.into_iter().flat_map(named) {
                let name = self.value_of(argument);
                self.site(argument, SiteKind::Reference, &name, vec![]);
            }
            return;
        }
        let before = self.f.sites.len();
        self.site(node, SiteKind::Call, &callee, self.arguments(list));
        let name = field(function, "name").unwrap_or(function);
        let count = type_arguments(&self.ty(name));
        if name.kind() == "generic_name" && self.f.sites.len() > before {
            self.f.sites.last_mut().unwrap().qualifier = Some(count.to_string().into());
        }
        self.given_arguments(list, &callee);
    }

    /// Visit the arguments of a call.
    ///
    /// Args:
    /// - `list`: `argument_list`, if the call has one.
    /// - `callee`: Normalized callee, empty if it is not known.
    fn given_arguments(&mut self, list: Option<Node<'t>>, callee: &str) {
        let args = self.arguments(list);
        let label = callee.rsplit('.').next().unwrap_or(callee).to_owned();
        let nodes = list.into_iter().flat_map(|list| of_kind(list, "argument"));
        for (i, argument) in nodes.enumerate() {
            let Some(value) = self.expression(argument) else {
                continue;
            };
            match value.kind() {
                "lambda_expression" | "anonymous_method_expression" if !callee.is_empty() => {
                    self.lambda(value, &label, callee, args.clone(), "");
                }
                "implicit_object_creation_expression" if !callee.is_empty() => {
                    let name = field(argument, "name").map(|name| self.text(name).to_owned());
                    let slot = name.unwrap_or_else(|| i.to_string());
                    let call = format!("{callee}({})", args.join(","));
                    self.untyped_creation(value, &format!("parameter[{slot},{call}].new"));
                }
                _ => self.visit(value),
            }
        }
    }

    /// Record `new Store(1) { Name = "a" }`.
    ///
    /// Args:
    /// - `node`: `object_creation_expression`.
    fn creation(&mut self, node: Node<'t>) {
        let Some(ty) = field(node, "type") else {
            return self.children(node);
        };
        let ty = self.ty(ty);
        let class = class_name(&ty).to_owned();
        let list = field(node, "arguments");
        self.type_site(node, SiteKind::Call, &ty, self.arguments(list));
        self.given_arguments(list, &class);
        if let Some(initializer) = field(node, "initializer") {
            self.initializer(initializer, &format!("as[{ty}]"));
        }
    }

    /// Record `new(1)`, which builds the type that its place expects.
    ///
    /// Args:
    /// - `node`: `implicit_object_creation_expression`.
    /// - `expected`: The type, an expression that ends in `.new` and has the type, or `?`.
    fn untyped_creation(&mut self, node: Node<'t>, expected: &str) {
        let list = of_kind(node, "argument_list").next();
        let is_class = !expected.ends_with(".new") && expected != "?";
        let callee = match expected {
            "?" => "as[?].new".to_owned(),
            _ if is_class => class_name(expected).to_owned(),
            _ => expected.to_owned(),
        };
        self.created.insert(
            node.id(),
            if is_class {
                expected.to_owned()
            } else {
                callee.clone()
            },
        );
        if is_class {
            self.type_site(node, SiteKind::Call, expected, self.arguments(list));
        } else {
            self.site(node, SiteKind::Call, &callee, self.arguments(list));
        }
        self.given_arguments(list, if is_class { &callee } else { "" });
        if let Some(initializer) = of_kind(node, "initializer_expression").next() {
            let value = self.value(node);
            self.initializer(initializer, &value);
        }
    }

    /// Record what the braces after `new Store` set or add.
    ///
    /// Args:
    /// - `node`: `initializer_expression`.
    /// - `object`: Normalized expression of the object.
    fn initializer(&mut self, node: Node<'t>, object: &str) {
        for item in named(node) {
            if item.kind() != "assignment_expression" {
                let args = if item.kind() == "initializer_expression" {
                    named(item).map(|part| self.value(part)).collect()
                } else {
                    vec![self.value(item)]
                };
                let add = join(object, "Add");
                let given = vec!["?"; args.len()].join(",");
                self.site(item, SiteKind::Implicit, &add, args);
                let parts = if item.kind() == "initializer_expression" {
                    named(item).collect()
                } else {
                    vec![item]
                };
                for (i, part) in parts.into_iter().enumerate() {
                    if part.kind() == "implicit_object_creation_expression" {
                        self.untyped_creation(part, &format!("parameter[{i},{add}({given})].new"));
                    } else {
                        self.visit(part);
                    }
                }
                continue;
            }
            let (Some(left), Some(right)) = (field(item, "left"), field(item, "right")) else {
                continue;
            };
            if left.kind() == "element_binding_expression" {
                let mut args: Vec<String> = of_kind(left, "argument")
                    .map(|argument| self.value_of(argument))
                    .collect();
                args.push(self.value(right));
                self.site(left, SiteKind::Implicit, &join(object, "Item"), args);
                self.children(left);
                self.visit(right);
                continue;
            }
            let member = join(object, &self.value(left));
            self.site(left, SiteKind::Write, &member, vec![]);
            match right.kind() {
                "initializer_expression" => self.initializer(right, &member),
                "implicit_object_creation_expression" => {
                    self.untyped_creation(right, &format!("{member}.new"));
                }
                _ => self.visit(right),
            }
        }
    }

    /// Visit `store with { Name = "a" }`.
    ///
    /// Args:
    /// - `node`: `with_expression`.
    fn with_expression(&mut self, node: Node<'t>) {
        let Some(object) = named(node).next() else {
            return;
        };
        self.visit(object);
        let object = self.value(object);
        for initializer in of_kind(node, "with_initializer") {
            let mut parts = named(initializer);
            let mut member = object.clone();
            if let Some(name) = parts.next() {
                member = join(&object, self.text(name));
                self.site(name, SiteKind::Write, &member, vec![]);
            }
            for value in parts {
                if value.kind() == "implicit_object_creation_expression" {
                    self.untyped_creation(value, &format!("{member}.new"));
                } else {
                    self.visit(value);
                }
            }
        }
    }

    /// Visit the values of `new { Name = x, y.Size }`.
    ///
    /// Args:
    /// - `node`: `anonymous_object_creation_expression`.
    fn anonymous_object(&mut self, node: Node<'t>) {
        for part in named(node) {
            let is_name = part.next_sibling().is_some_and(|next| next.kind() == "=");
            if !is_name {
                self.visit(part);
            }
        }
    }

    /// Record a class that the code checks a value for, takes as a value or as a type argument.
    /// For an array, a nullable type or a tuple these are the classes in it.
    ///
    /// Args:
    /// - `node`: Its type.
    fn class_use(&mut self, node: Node<'t>) {
        let ty = self.ty(node);
        let is_name = matches!(
            node.kind(),
            "identifier"
                | "generic_name"
                | "qualified_name"
                | "alias_qualified_name"
                | "member_access_expression"
        );
        if is_name && ty != "?" {
            self.type_site(node, SiteKind::Reference, &ty, vec![]);
        }
        match node.kind() {
            "array_type" | "nullable_type" => {
                if let Some(inner) = field(node, "type") {
                    self.class_use(inner);
                }
            }
            "tuple_type" => {
                for part in named(node).filter_map(|part| field(part, "type")) {
                    self.class_use(part);
                }
            }
            _ => {
                for argument in of_kind(node, "type_argument_list").flat_map(named) {
                    self.class_use(argument);
                }
            }
        }
    }

    /// Record the indexer that `store[1]` runs.
    ///
    /// Args:
    /// - `node`: `element_access_expression` or `element_binding_expression`.
    fn element(&mut self, node: Node<'t>) {
        let (object, list) = match field(node, "expression") {
            Some(object) => {
                self.visit(object);
                (Some(object), field(node, "subscript"))
            }
            None => (self.bound_to(node), Some(node)),
        };
        let object = object.map_or_else(|| "?".into(), |object| self.value(object));
        self.site(
            node,
            SiteKind::Implicit,
            &join(&object, "Item"),
            self.arguments(list),
        );
        self.given_arguments(list, "");
    }

    /// Record what an assignment writes, and visit what is evaluated for it.
    ///
    /// Args:
    /// - `node`: `assignment_expression`.
    fn assignment(&mut self, node: Node<'t>) {
        let (Some(left), Some(right)) = (field(node, "left"), field(node, "right")) else {
            return self.children(node);
        };
        let sign = self.sign(node);
        if matches!(left.kind(), "tuple_expression" | "declaration_expression") {
            self.visit(right);
            let value = self.value(right);
            self.declared(left, &value);
            let names = of_kind(left, "parenthesized_variable_designation").next();
            let count = named(names.unwrap_or(left)).count();
            let call = join(&value, "Deconstruct");
            self.site(left, SiteKind::Implicit, &call, vec!["?".into(); count]);
            return;
        }
        if sign != "=" {
            // `x.Count += 1` reads it first.
            self.visit(left);
            if let Some(name) = operator(sign, 2) {
                self.operator_use(node, name, &[left, right]);
            }
        }
        self.write(left);
        match right.kind() {
            "implicit_object_creation_expression" => {
                let target = format!("{}.new", self.value(left));
                self.untyped_creation(right, &target);
            }
            _ => self.visit(right),
        }
    }

    /// Record a write to a variable or member.
    ///
    /// Args:
    /// - `node`: What is written.
    fn write(&mut self, node: Node<'t>) {
        match node.kind() {
            "identifier" => self.site(node, SiteKind::Write, self.text(node), vec![]),
            "member_access_expression" | "member_binding_expression" => {
                self.receiver(node);
                let expr = self.member(node);
                self.site(node, SiteKind::Write, &expr, vec![]);
            }
            "conditional_access_expression" => {
                let condition = field(node, "condition");
                for part in named(node) {
                    if Some(part) == condition {
                        self.visit(part);
                    } else {
                        self.write(part);
                    }
                }
            }
            _ => self.visit(node),
        }
    }

    /// Record the operator of a project type that an expression can run.
    ///
    /// Args:
    /// - `node`: The expression.
    /// - `name`: Name of the operator's method.
    /// - `operands`: Its operands. The type of any of them can define it.
    fn operator_use(&mut self, node: Node<'t>, name: &str, operands: &[Node<'t>]) {
        let typed: Vec<String> = operands
            .iter()
            .filter(|operand| !is_constant(**operand) && operand.kind() != "null_literal")
            .map(|operand| self.value(*operand))
            .collect();
        let on = match typed.as_slice() {
            [] => return,
            [only] => only.clone(),
            _ => format!("when[{}]", typed.join(",")),
        };
        let args = operands
            .iter()
            .map(|operand| self.value(*operand))
            .collect();
        self.site(node, SiteKind::Implicit, &join(&on, name), args);
    }

    /// Visit an expression with an operator between two operands.
    ///
    /// Args:
    /// - `node`: `binary_expression`.
    fn binary(&mut self, node: Node<'t>) {
        let (Some(left), Some(right)) = (field(node, "left"), field(node, "right")) else {
            return self.children(node);
        };
        self.visit(left);
        self.visit(right);
        if let Some(name) = operator(self.sign(node), 2) {
            self.operator_use(node, name, &[left, right]);
        }
    }

    /// Visit an expression with an operator before or after its operand.
    ///
    /// Args:
    /// - `node`: The expression.
    fn unary(&mut self, node: Node<'t>) {
        let Some(operand) = self.expression(node) else {
            return;
        };
        self.visit(operand);
        let sign = self.sign(node);
        // `x!` only calms the compiler.
        if node.kind() == "postfix_unary_expression" && sign == "!" {
            return;
        }
        if let Some(name) = operator(sign, 1) {
            self.operator_use(node, name, &[operand]);
            if matches!(sign, "++" | "--") {
                self.write(operand);
            }
        }
    }

    /// Record a string that may be a qualified name.
    ///
    /// Args:
    /// - `node`: A string literal.
    fn string(&mut self, node: Node<'t>) {
        let text = self.text(node).trim_start_matches('@').trim_matches('"');
        let is_name = text.contains('.')
            && text
                .split('.')
                .all(|part| part.starts_with(|c: char| c.is_alphabetic() || c == '_'))
            && text
                .chars()
                .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.'));
        if is_name {
            self.site(node, SiteKind::NameInText, text, vec![]);
        }
    }
}
