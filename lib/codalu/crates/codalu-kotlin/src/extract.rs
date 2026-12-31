//! Walk one Kotlin file and record its units, uses, imports and types.
//!
//! The walk visits every node. A kind of node without a rule of its own is passed through to
//! its children, so that a call inside it is never lost.

mod text;

use crate::library;
use crate::syntax::{Kind, Node, Tree, with_tree};
use codalu_core::jvm::{accessor_property, is_platform_type};
use codalu_core::{
    Access, CallShape, Facts, FunctionLiteral, LocalKind, Scope, Scoping, SiteKind, Unit, join,
};
use std::collections::{BTreeMap, BTreeSet};
use std::ops::Range;
use text::identifier;

/// Extract the facts of one Kotlin file.
///
/// Args:
/// - `text`: Decoded source without a byte order mark, shorter than 4 GiB.
/// - `script`: True for a `.kts` file.
///
/// Returns:
/// The file's facts. For a file with a syntax error, or one that nests too deeply to parse,
/// [`Facts::broken`] with the reason. The package is known in both cases, except in a file that
/// was not parsed at all.
pub fn extract(text: &str, script: bool) -> Facts {
    let facts = with_tree(text, script, |tree, problem| {
        let package = tree
            .child(Tree::ROOT, Kind::PACKAGE_DIRECTIVE)
            .and_then(|directive| tree.expression(directive))
            .map_or_else(String::new, |name| text::path(tree, name));
        let scoping = Scoping {
            package,
            inner_packages: BTreeSet::new(),
            shared_imports: vec![],
            companions: BTreeMap::new(),
            delegates: BTreeMap::new(),
            generated: BTreeMap::new(),
            literals: BTreeMap::new(),
            library: library::call,
            library_property: |_, name| library::property(name),
            function_type: |_, _| None,
            implicit_package: |_| None,
            supertypes: |_| None,
            is_final: library::is_final,
            is_platform_type,
            nearest_call: false,
            separate_names: false,
        };
        if let Some(problem) = problem {
            let line = text[..problem.offset as usize].matches('\n').count() + 1;
            let mut facts = Facts::broken(text, format!("{} at line {line}", problem.message));
            facts.scoping = Some(scoping);
            return facts;
        }
        let mut walk = Walk {
            t: tree,
            source: text,
            f: Facts::new(text),
            scoping,
            owner: 0,
            scope: Scope::Unit(0),
            is_script: script,
            in_class: false,
            class_values: vec![],
            objects: BTreeMap::new(),
            literals: BTreeMap::new(),
        };
        walk.file();
        walk.f.scoping = Some(walk.scoping);
        walk.f.finish(text)
    });
    facts.unwrap_or_else(|problem| Facts::broken(text, problem.message))
}

/// Parts of a function's or constructor's parameter.
struct Parameter {
    /// Name.
    name: String,
    /// Normalized type, as [`Walk::ty`] writes it.
    ty: String,
    /// True for `vararg`.
    variadic: bool,
    /// True if it has a default value.
    optional: bool,
    /// True for a `val` or `var` of a primary constructor.
    is_field: bool,
}

/// State of the walk along one file.
struct Walk<'t> {
    /// The file's tree.
    t: &'t Tree<'t>,
    /// The file's text.
    source: &'t str,
    /// Facts found so far.
    f: Facts,
    /// Names and members of the file for lookups across files.
    scoping: Scoping,
    /// Index of the unit that the uses belong to.
    owner: usize,
    /// Scope in which names are looked up.
    scope: Scope,
    /// True for a `.kts` file, whose top-level names no other file sees.
    is_script: bool,
    /// True while the direct members of a class are visited.
    in_class: bool,
    /// Constructor parameters of the class around the place that are no fields, with their
    /// types: only property initializers and `init` blocks see them.
    class_values: Vec<(String, String)>,
    /// Unit names, without the scope around them, of the `object : T { }` expressions visited.
    objects: BTreeMap<Node, String>,
    /// Scope names of the function literals visited.
    literals: BTreeMap<Node, String>,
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
        join(self.f.scope_name(self.scope), name)
    }

    /// Record a use in the current unit and scope.
    ///
    /// Args:
    /// - `range`: Place of the use.
    /// - `kind`: What the use does.
    /// - `expr`: Normalized expression, or nothing to record if it is empty.
    /// - `args`: Normalized arguments.
    fn site(&mut self, range: Range<usize>, kind: SiteKind, expr: &str, args: Vec<String>) {
        if expr.is_empty() {
            return;
        }
        self.f.site(
            self.owner,
            range.start as u32,
            range.end as u32,
            kind,
            expr,
            args,
        );
        self.f.sites.last_mut().unwrap().scope = self.scope;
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

    /// Visit nodes in a new block that keeps its names to itself.
    ///
    /// Args:
    /// - `label`: What the block is.
    /// - `then`: What to do in it.
    fn block(&mut self, label: &str, then: impl FnOnce(&mut Self)) {
        let around = self.f.scope_name(self.scope).to_owned();
        let scope = self.f.local_scope(&around, label, LocalKind::Block);
        self.within(scope, self.owner, then);
    }

    /// Visit all children of a node.
    ///
    /// Args:
    /// - `node`: The node.
    fn children(&mut self, node: Node) {
        for child in self.t.children(node) {
            self.visit(child);
        }
    }

    /// Visit the file: its imports, then its declarations. The statements of a script are in a
    /// block of their own, because a type check among them narrows a variable.
    fn file(&mut self) {
        let mut statements = vec![];
        let mut queue: Vec<Node> = self.t.children(Tree::ROOT).collect();
        queue.reverse();
        while let Some(node) = queue.pop() {
            match self.t.kind(node) {
                Kind::PACKAGE_DIRECTIVE => {}
                // `val x = 1` of a script is inside SCRIPT and BLOCK.
                Kind::SCRIPT | Kind::BLOCK => {
                    let inner: Vec<Node> = self.t.children(node).collect();
                    queue.extend(inner.into_iter().rev());
                }
                Kind::IMPORT_LIST => {
                    for import in self.t.children(node) {
                        self.import(import);
                    }
                }
                Kind::CLASS
                | Kind::OBJECT_DECLARATION
                | Kind::FUN
                | Kind::PROPERTY
                | Kind::TYPEALIAS
                | Kind::FILE_ANNOTATION_LIST => self.visit(node),
                _ => statements.push(node),
            }
        }
        if !statements.is_empty() {
            self.block("script", |walk| {
                for node in statements {
                    walk.visit(node);
                }
            });
        }
    }

    /// Record one import.
    ///
    /// Args:
    /// - `node`: `IMPORT_DIRECTIVE`.
    fn import(&mut self, node: Node) {
        let Some(path) = self.t.expression(node) else {
            return;
        };
        let path = text::path(self.t, path);
        if self.t.child(node, Kind::MUL).is_some() {
            let all = format!("{path}.*");
            self.f.alias("*".into(), all.clone());
            self.site(self.t.range(node), SiteKind::Import, &all, vec![]);
            return;
        }
        let alias = self
            .t
            .child(node, Kind::IMPORT_ALIAS)
            .and_then(|alias| self.t.child(alias, Kind::IDENTIFIER))
            .map(|name| identifier(self.t.text(name)));
        let kind = if alias.is_some() {
            SiteKind::Alias
        } else {
            SiteKind::Import
        };
        let local = alias.unwrap_or_else(|| path.rsplit('.').next().unwrap_or(&path).to_owned());
        self.f.alias(local, path.clone());
        self.site(self.t.range(node), kind, &path, vec![]);
    }

    /// Visit one node by its kind.
    ///
    /// Args:
    /// - `node`: Any node of the tree.
    fn visit(&mut self, node: Node) {
        match self.t.kind(node) {
            Kind::CLASS | Kind::OBJECT_DECLARATION => self.class(node),
            Kind::OBJECT_LITERAL => self.object_literal(node),
            Kind::ENUM_ENTRY => self.enum_entry(node),
            Kind::FUN => self.function(node),
            Kind::PROPERTY => self.property(node),
            Kind::TYPEALIAS => self.type_alias(node),
            Kind::CLASS_INITIALIZER => self.initializer(node),
            Kind::SECONDARY_CONSTRUCTOR => self.secondary_constructor(node),
            Kind::DESTRUCTURING_DECLARATION => self.destructuring(node),
            Kind::ANNOTATION_ENTRY => self.annotation(node),
            Kind::CALL_EXPRESSION => self.call(node, None),
            Kind::DOT_QUALIFIED_EXPRESSION | Kind::SAFE_ACCESS_EXPRESSION => self.member(node),
            Kind::REFERENCE_EXPRESSION => self.read(node, SiteKind::Read),
            Kind::CALLABLE_REFERENCE_EXPRESSION => self.callable_reference(node),
            Kind::CLASS_LITERAL_EXPRESSION => {
                if let Some(class) = self.t.expression(node) {
                    self.type_use(class);
                }
            }
            Kind::BINARY_EXPRESSION => self.binary(node),
            Kind::PREFIX_EXPRESSION | Kind::POSTFIX_EXPRESSION => self.unary(node),
            Kind::IS_EXPRESSION => self.type_check(node),
            Kind::BINARY_WITH_TYPE => {
                self.children(node);
                if let Some(value) = self.t.expression(node)
                    && let Some(ty) = self.t.child(node, Kind::TYPE_REFERENCE)
                {
                    self.narrow(value, ty);
                }
            }
            Kind::ARRAY_ACCESS_EXPRESSION => {
                self.indexed_call(node, node, "get", None);
                self.children(node);
            }
            Kind::LAMBDA_EXPRESSION => self.literal(node, "literal", "", vec![], ""),
            Kind::STRING_TEMPLATE => self.string(node),
            Kind::THEN => self.block("then", |walk| walk.children(node)),
            Kind::ELSE => self.block("else", |walk| walk.children(node)),
            Kind::TRY => {
                for child in self.t.children(node) {
                    if self.t.kind(child) == Kind::BLOCK {
                        self.block("try", |walk| walk.children(child));
                    } else {
                        self.visit(child);
                    }
                }
            }
            Kind::CATCH => self.block("catch", |walk| {
                for parameter in walk.parameters(node) {
                    let key = walk.name(&parameter.name);
                    walk.f.bind(key, parameter.ty);
                }
                walk.children(node);
            }),
            Kind::FINALLY => self.block("finally", |walk| walk.children(node)),
            Kind::FOR => self.for_loop(node),
            Kind::WHILE | Kind::DO_WHILE => self.block("while", |walk| walk.children(node)),
            Kind::WHEN => self.when(node),
            // A type names a class and does not run it. A constructor call among the types of
            // a class is handled there.
            Kind::TYPE_REFERENCE
            | Kind::TYPE_ARGUMENT_LIST
            | Kind::TYPE_PARAMETER_LIST
            | Kind::TYPE_CONSTRAINT_LIST
            | Kind::VALUE_PARAMETER_LIST
            | Kind::VALUE_ARGUMENT_NAME
            | Kind::LABEL_QUALIFIER
            | Kind::THIS_EXPRESSION
            | Kind::SUPER_EXPRESSION
            | Kind::DOC_COMMENT => {}
            _ => self.children(node),
        }
    }

    // ---- declarations ----

    /// Collect the kinds of the entries in the modifier list of a declaration.
    ///
    /// Args:
    /// - `node`: The declaration.
    ///
    /// Returns:
    /// The kinds of the modifier keywords, and of annotations and other entries of the list.
    fn modifiers(&self, node: Node) -> Vec<Kind> {
        let list = self.t.child(node, Kind::MODIFIER_LIST);
        list.into_iter()
            .flat_map(|list| self.t.children(list))
            .map(|modifier| self.t.kind(modifier))
            .collect()
    }

    /// Add a unit.
    ///
    /// Args:
    /// - `node`: The whole declaration, with its documentation and annotations.
    /// - `name`: File-local name.
    /// - `kind`: Kind of unit.
    /// - `body`: First node that is no longer part of the signature.
    ///
    /// Returns:
    /// Index of the unit.
    fn declare(
        &mut self,
        node: Node,
        name: String,
        kind: &'static str,
        body: Option<Node>,
    ) -> usize {
        let range = self.t.range(node);
        let first = self
            .t
            .children(node)
            .next()
            .map_or(range.start, |child| self.t.range(child).start);
        let end = body.map_or(range.end, |body| self.t.range(body).start);
        let signature = self.source[first..end.max(first)].trim();
        let signature = signature.trim_end_matches('=').trim_end();
        let doc = self
            .t
            .child(node, Kind::DOC_COMMENT)
            .map_or_else(String::new, |doc| text::documentation(self.t.text(doc)));
        let unit = Unit {
            name,
            kind,
            start: range.start as u32,
            end: range.end as u32,
            signature: signature.to_owned(),
            doc,
            ..Unit::default()
        };
        self.f.define(unit, self.source)
    }

    /// Visit the annotations of a declaration as uses that belong to its unit.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `unit`: Its unit.
    fn annotations(&mut self, node: Node, unit: usize) {
        if let Some(list) = self.t.child(node, Kind::MODIFIER_LIST) {
            self.within(self.scope, unit, |walk| walk.children(list));
        }
    }

    /// Record an annotation, which is built like an instance of its class.
    ///
    /// Args:
    /// - `node`: `ANNOTATION_ENTRY`.
    fn annotation(&mut self, node: Node) {
        let args = self.t.child(node, Kind::VALUE_ARGUMENT_LIST);
        if let Some(callee) = self.t.child(node, Kind::CONSTRUCTOR_CALLEE) {
            let class = self.constructed(callee);
            let values = args.map_or_else(Vec::new, |args| self.arguments(args));
            self.site(self.t.range(node), SiteKind::Decorate, &class, values);
        }
        if let Some(args) = args {
            self.children(args);
        }
    }

    /// Read the class name of a `CONSTRUCTOR_CALLEE`.
    ///
    /// Args:
    /// - `callee`: The node.
    ///
    /// Returns:
    /// The class without type arguments, empty in the entries of an enum.
    fn constructed(&self, callee: Node) -> String {
        let ty = self.t.child(callee, Kind::TYPE_REFERENCE);
        let ty = ty.map_or_else(String::new, |ty| self.ty(ty));
        ty.split('[').next().unwrap_or_default().to_owned()
    }

    /// Record the bounds of type parameters in a scope.
    ///
    /// Args:
    /// - `node`: Declaration with `TYPE_PARAMETER_LIST` and `TYPE_CONSTRAINT_LIST`.
    /// - `scope`: File-local name of the scope that sees them.
    fn type_parameters(&mut self, node: Node, scope: &str) {
        let mut bounds: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for list in [Kind::TYPE_PARAMETER_LIST, Kind::TYPE_CONSTRAINT_LIST] {
            for item in self
                .t
                .child(node, list)
                .into_iter()
                .flat_map(|l| self.t.children(l))
            {
                let name = self
                    .t
                    .child(item, Kind::IDENTIFIER)
                    .or_else(|| self.t.child(item, Kind::REFERENCE_EXPRESSION));
                let Some(name) = name else {
                    continue;
                };
                let entry = bounds.entry(identifier(self.t.text(name))).or_default();
                if let Some(ty) = self.t.child(item, Kind::TYPE_REFERENCE) {
                    entry.push(self.ty(ty));
                }
            }
        }
        for (name, types) in bounds {
            let bound = if types.is_empty() {
                "?".into()
            } else {
                types.join("|")
            };
            self.f.type_bounds.insert(join(scope, &name), bound);
        }
    }

    /// Read a parameter list.
    ///
    /// Args:
    /// - `node`: Node with a `VALUE_PARAMETER_LIST`.
    ///
    /// Returns:
    /// The parameters that have a name, in order.
    fn parameters(&self, node: Node) -> Vec<Parameter> {
        let list = self.t.child(node, Kind::VALUE_PARAMETER_LIST);
        let nodes = list.into_iter().flat_map(|list| self.t.children(list));
        nodes
            .filter(|&p| self.t.kind(p) == Kind::VALUE_PARAMETER)
            .filter_map(|p| {
                let name = self.t.child(p, Kind::IDENTIFIER)?;
                let ty = self.t.child(p, Kind::TYPE_REFERENCE);
                Some(Parameter {
                    name: identifier(self.t.text(name)),
                    ty: ty.map_or_else(|| "?".into(), |ty| self.ty(ty)),
                    variadic: self.modifiers(p).contains(&Kind::VARARG_KEYWORD),
                    optional: self.t.child(p, Kind::EQ).is_some(),
                    is_field: self.t.child(p, Kind::VAL_KEYWORD).is_some()
                        || self.t.child(p, Kind::VAR_KEYWORD).is_some(),
                })
            })
            .collect()
    }

    /// Store the parameters of a function in its unit and scope, and visit default values and
    /// annotations there.
    ///
    /// Args:
    /// - `node`: Node with the `VALUE_PARAMETER_LIST`.
    /// - `unit`: The function's unit. The current scope has to be the function's.
    /// - `overrides`: True if the function may inherit default values that are not written.
    fn take_parameters(&mut self, node: Node, unit: usize, overrides: bool) {
        let parameters = self.parameters(node);
        let required = |p: &&Parameter| !p.optional && !p.variadic;
        let variadic = parameters.iter().any(|p| p.variadic);
        let shape = CallShape {
            min_pos: if overrides {
                0
            } else {
                parameters.iter().filter(required).count() as u32
            },
            max_pos: (!variadic).then_some(parameters.len() as u32),
            kw_names: parameters.iter().map(|p| p.name.clone()).collect(),
            // A call through the base class uses the names of the base class.
            has_kwargs: overrides,
            ..CallShape::default()
        };
        self.f.units[unit].call_shape = Some(shape);
        for p in parameters {
            let ty = if p.variadic {
                format!("Array[{}]", p.ty)
            } else {
                p.ty.clone()
            };
            self.f.bind(self.name(&p.name), ty);
            self.f.units[unit].params.push((p.name, p.ty));
        }
        let list = self.t.child(node, Kind::VALUE_PARAMETER_LIST);
        let nodes: Vec<Node> = list.into_iter().flat_map(|l| self.t.children(l)).collect();
        for p in nodes {
            if self.t.kind(p) != Kind::VALUE_PARAMETER {
                continue;
            }
            if let Some(list) = self.t.child(p, Kind::MODIFIER_LIST) {
                self.children(list);
            }
            if let Some(value) = self.t.after(p, Kind::EQ) {
                let expected = self.t.child(p, Kind::TYPE_REFERENCE);
                let expected = expected.map_or_else(String::new, |ty| self.ty(ty));
                self.value_given(value, &expected);
            }
        }
    }

    /// Visit a value that a declared type receives. A function literal learns its receiver and
    /// parameters from that type.
    ///
    /// Args:
    /// - `value`: The expression.
    /// - `expected`: Declared type, empty without one.
    fn value_given(&mut self, value: Node, expected: &str) {
        if self.t.kind(value) == Kind::LAMBDA_EXPRESSION {
            self.literal(value, "literal", "", vec![], expected);
        } else {
            self.visit(value);
        }
    }

    /// Record what context parameters bring into a function. Those without a name are
    /// receivers that Codalu does not model.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn context_parameters(&mut self, node: Node) {
        let list = self.t.child(node, Kind::MODIFIER_LIST);
        let contexts = list
            .into_iter()
            .flat_map(|list| self.t.children(list))
            .chain(self.t.children(node))
            .filter(|&child| self.t.kind(child) == Kind::CONTEXT_PARAMETER_LIST);
        for item in contexts
            .flat_map(|c| self.t.children(c))
            .collect::<Vec<_>>()
        {
            let ty = self.t.child(item, Kind::TYPE_REFERENCE);
            match (self.t.child(item, Kind::IDENTIFIER), ty) {
                (Some(name), Some(ty)) => {
                    let key = self.name(&identifier(self.t.text(name)));
                    self.f.bind(key, self.ty(ty));
                }
                (None, Some(_)) => {
                    let line = self.t.line(item);
                    self.f
                        .gaps
                        .push(format!("context receiver without a name at line {line}"));
                }
                _ => {}
            }
        }
    }

    /// Record a function: a method, a top-level or local function, or an anonymous one.
    ///
    /// Args:
    /// - `node`: `FUN`.
    fn function(&mut self, node: Node) {
        let body = self
            .t
            .child(node, Kind::BLOCK)
            .or_else(|| self.t.child(node, Kind::EQ));
        let Some(name) = self.t.child(node, Kind::IDENTIFIER) else {
            self.anonymous_function(node);
            return;
        };
        let name = identifier(self.t.text(name));
        let modifiers = self.modifiers(node);
        let has = |kind: Kind| modifiers.contains(&kind);
        let kind = if self.in_class { "method" } else { "function" };
        let is_top = self.scope == Scope::Unit(0);
        let index = self.declare(node, self.name(&name), kind, body);
        let mut before_name = self
            .t
            .children(node)
            .take_while(|&child| self.t.kind(child) != Kind::IDENTIFIER);
        let receiver = before_name.find(|&child| self.t.kind(child) == Kind::TYPE_REFERENCE);
        let result = self.t.after(node, Kind::COLON);
        let overrides = has(Kind::OVERRIDE_KEYWORD);
        let count = self.parameters(node).len();
        let unit = &mut self.f.units[index];
        unit.declared.overrides = overrides;
        unit.declared.is_abstract = self.in_class && body.is_none();
        unit.declared.expected = has(Kind::EXPECT_KEYWORD);
        unit.declared.file_private = is_top && (self.is_script || has(Kind::PRIVATE_KEYWORD));
        unit.declared.runs_on_call = name == "invoke" && (overrides || has(Kind::OPERATOR_KEYWORD));
        if overrides || has(Kind::OPERATOR_KEYWORD) {
            unit.convention = text::convention(&name, count);
        }
        if overrides {
            unit.declared.property = accessor_property(&name, count);
        }
        self.annotations(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            let scope = walk.name("");
            walk.type_parameters(node, &scope);
            walk.context_parameters(node);
            if let Some(receiver) = receiver {
                let ty = walk.ty(receiver);
                walk.f.bind(walk.name("this"), ty.clone());
                walk.f.units[index].declared.receiver = Some(ty);
            }
            walk.take_parameters(node, index, overrides);
            let expected = result.map_or_else(String::new, |ty| walk.ty(ty));
            match body {
                Some(eq) if walk.t.kind(eq) == Kind::EQ => {
                    if let Some(value) = walk.t.after(node, Kind::EQ) {
                        walk.value_given(value, &expected);
                        if expected.is_empty() {
                            let returned = walk.value(value);
                            walk.f.units[index].declared.returned = Some(returned);
                        }
                    }
                }
                Some(block) => walk.children(block),
                None => {}
            }
            let is_expression = walk.f.units[index].declared.returned.is_some();
            walk.f.units[index].returns = match expected.as_str() {
                "" if !is_expression => "Unit".into(),
                _ => expected,
            };
        });
    }

    /// Visit a function without a name. Like a function literal it belongs to the unit around it.
    ///
    /// Args:
    /// - `node`: `FUN` without an identifier.
    fn anonymous_function(&mut self, node: Node) {
        let around = self.name("");
        let scope = self.f.local_scope(&around, "fun", LocalKind::Function);
        self.within(scope, self.owner, |walk| {
            for p in walk.parameters(node) {
                walk.f.bind(walk.name(&p.name), p.ty);
            }
            if let Some(receiver) = walk.receiver_type(node) {
                walk.f.bind(walk.name("this"), receiver);
            }
            walk.children(node);
        });
    }

    /// Read the type that an extension or an anonymous function with a receiver is called on.
    ///
    /// Args:
    /// - `node`: `FUN` or `PROPERTY`.
    ///
    /// Returns:
    /// The normalized type written before a dot, or `None`.
    fn receiver_type(&self, node: Node) -> Option<String> {
        let mut children = self.t.children(node).peekable();
        while let Some(child) = children.next() {
            if self.t.kind(child) == Kind::TYPE_REFERENCE
                && children
                    .peek()
                    .is_some_and(|&next| self.t.kind(next) == Kind::DOT)
            {
                return Some(self.ty(child));
            }
        }
        None
    }

    /// Record a type alias.
    ///
    /// Args:
    /// - `node`: `TYPEALIAS`.
    fn type_alias(&mut self, node: Node) {
        let (Some(name), Some(ty)) = (
            self.t.child(node, Kind::IDENTIFIER),
            self.t.child(node, Kind::TYPE_REFERENCE),
        ) else {
            return;
        };
        let name = self.name(&identifier(self.t.text(name)));
        let is_top = self.scope == Scope::Unit(0);
        let private = self.modifiers(node).contains(&Kind::PRIVATE_KEYWORD);
        let index = self.declare(node, name, "alias", None);
        self.f.units[index].declared.file_private = is_top && (self.is_script || private);
        self.f.units[index].is_static = true;
        let name = self.f.units[index].name.clone();
        self.type_parameters(node, &name);
        let ty = self.ty(ty);
        self.f.type_aliases.insert(name, ty);
        self.annotations(node, index);
    }

    /// Record a class, interface or object with everything in it.
    ///
    /// Args:
    /// - `node`: `CLASS` or `OBJECT_DECLARATION`.
    fn class(&mut self, node: Node) {
        let modifiers = self.modifiers(node);
        let companion = modifiers.contains(&Kind::COMPANION_KEYWORD);
        let name = match self.t.child(node, Kind::IDENTIFIER) {
            Some(name) => identifier(self.t.text(name)),
            None if companion => "Companion".into(),
            None => return self.children(node),
        };
        let around = self.f.scope_name(self.scope).to_owned();
        let index = self.define_class(node, &name, &modifiers);
        if companion {
            let local = self.f.units[index].name.clone();
            self.scoping.companions.insert(around, local);
        }
    }

    /// Record an `object : Listener { }` expression as a class that is named after its first
    /// base class.
    ///
    /// Args:
    /// - `node`: `OBJECT_LITERAL`.
    fn object_literal(&mut self, node: Node) {
        let Some(object) = self.t.child(node, Kind::OBJECT_DECLARATION) else {
            return self.children(node);
        };
        let (bases, _) = self.bases(object);
        let name = match bases.first() {
            Some(base) => {
                let base = base.split('[').next().unwrap_or(base);
                format!("object-{}", base.rsplit('.').next().unwrap_or(base))
            }
            None => "object".into(),
        };
        let index = self.define_class(object, &name, &[]);
        let full = &self.f.units[index].name;
        let local = full.rsplit('.').next().unwrap_or(full).to_owned();
        self.objects.insert(node, local);
    }

    /// Read the base classes of a class.
    ///
    /// Args:
    /// - `node`: `CLASS` or `OBJECT_DECLARATION`.
    ///
    /// Returns:
    /// The types, the one that is built with a call first because it is the base class and the
    /// others are interfaces; and those whose members are forwarded to another object.
    fn bases(&self, node: Node) -> (Vec<String>, Vec<String>) {
        let mut classes = vec![];
        let mut interfaces = vec![];
        let mut forwarded = vec![];
        let list = self.t.child(node, Kind::SUPER_TYPE_LIST);
        for entry in list.into_iter().flat_map(|list| self.t.children(list)) {
            if let Some(callee) = self.t.child(entry, Kind::CONSTRUCTOR_CALLEE) {
                classes.push(self.constructed(callee));
            } else if let Some(ty) = self.t.child(entry, Kind::TYPE_REFERENCE) {
                let ty = self.ty(ty);
                if self.t.kind(entry) == Kind::DELEGATED_SUPER_TYPE_ENTRY {
                    forwarded.push(ty.clone());
                }
                interfaces.push(ty);
            }
        }
        classes.extend(interfaces);
        (classes, forwarded)
    }

    /// Add the unit of a class and visit its constructor, base classes and members.
    ///
    /// Args:
    /// - `node`: `CLASS` or `OBJECT_DECLARATION`.
    /// - `name`: Bare name.
    /// - `modifiers`: Its modifier keywords.
    ///
    /// Returns:
    /// Index of the unit.
    fn define_class(&mut self, node: Node, name: &str, modifiers: &[Kind]) -> usize {
        let has = |kind: Kind| modifiers.contains(&kind);
        let is_top = self.scope == Scope::Unit(0);
        let nested = self.in_class && !has(Kind::INNER_KEYWORD);
        let body = self.t.child(node, Kind::CLASS_BODY);
        let index = self.declare(node, self.name(name), "class", body);
        let (bases, forwarded) = self.bases(node);
        let interface = self.t.child(node, Kind::INTERFACE_KEYWORD).is_some();
        let is_object = self.t.kind(node) == Kind::OBJECT_DECLARATION;
        let unit = &mut self.f.units[index];
        unit.bases = bases;
        unit.is_static = nested;
        unit.declared.is_object = is_object;
        unit.declared.is_interface = interface;
        unit.declared.expected = has(Kind::EXPECT_KEYWORD);
        unit.declared.actual = has(Kind::ACTUAL_KEYWORD);
        unit.declared.file_private = is_top && (self.is_script || has(Kind::PRIVATE_KEYWORD));
        // What stands behind an `expect class` can be an alias of a library type.
        let open = [
            Kind::OPEN_KEYWORD,
            Kind::ABSTRACT_KEYWORD,
            Kind::EXPECT_KEYWORD,
        ];
        unit.declared.open = !has(Kind::SEALED_KEYWORD) && (interface || open.into_iter().any(has));
        let class = unit.name.clone();
        if !forwarded.is_empty() {
            self.scoping.delegates.insert(class.clone(), forwarded);
        }
        self.annotations(node, index);
        self.type_parameters(node, &class);
        let scope = Scope::Unit(index as u32);
        let outer_values = std::mem::take(&mut self.class_values);
        let constructor = self.t.child(node, Kind::PRIMARY_CONSTRUCTOR);
        let built = constructor.map(|constructor| {
            let unit = self.primary_constructor(constructor, scope, &class);
            if has(Kind::DATA_KEYWORD) {
                let source = self.f.units[unit].name.clone();
                let count = self.f.units[unit].params.len();
                let parts = (1..=count).map(|i| format!("component{i}"));
                // `copy` returns the class itself.
                let copy = join(&class, "copy");
                self.f.bind(copy, format!("fun[{name}]"));
                for member in parts.chain(["copy".to_owned()]) {
                    let member = join(&class, &member);
                    self.scoping.generated.insert(member, source.clone());
                }
            }
            unit
        });
        // The base class is built with the constructor's parameters in sight.
        let builder = built.unwrap_or(index);
        self.within(Scope::Unit(builder as u32), builder, |walk| {
            let list = walk.t.child(node, Kind::SUPER_TYPE_LIST);
            let entries: Vec<Node> = list.into_iter().flat_map(|l| walk.t.children(l)).collect();
            for entry in entries {
                walk.base_entry(entry);
            }
        });
        if let Some(body) = body {
            self.within(scope, index, |walk| {
                for member in walk.t.children(body).collect::<Vec<_>>() {
                    walk.in_class = true;
                    walk.visit(member);
                }
            });
        }
        self.class_values = outer_values;
        index
    }

    /// Record how a class builds its base class, or visit the object it forwards to.
    ///
    /// Args:
    /// - `entry`: One entry of a `SUPER_TYPE_LIST`.
    fn base_entry(&mut self, entry: Node) {
        let args = self.t.child(entry, Kind::VALUE_ARGUMENT_LIST);
        if let Some(callee) = self.t.child(entry, Kind::CONSTRUCTOR_CALLEE) {
            let class = self.constructed(callee);
            let values = args.map_or_else(Vec::new, |args| self.arguments(args));
            self.site(self.t.range(entry), SiteKind::Call, &class, values);
            if let Some(args) = args {
                self.given_arguments(args, &class);
            }
        } else if let Some(object) = self.t.after(entry, Kind::BY_KEYWORD) {
            self.visit(object);
        }
    }

    /// Record a primary constructor and the fields it declares.
    ///
    /// Args:
    /// - `node`: `PRIMARY_CONSTRUCTOR`.
    /// - `scope`: Scope of the class.
    /// - `class`: File-local name of the class.
    ///
    /// Returns:
    /// Index of the constructor's unit.
    fn primary_constructor(&mut self, node: Node, scope: Scope, class: &str) -> usize {
        let name = join(class, "constructor");
        let index = self.declare(node, name, "method", None);
        for p in self.parameters(node) {
            let ty = if p.variadic {
                format!("Array[{}]", p.ty)
            } else {
                p.ty
            };
            if p.is_field {
                self.f.bind(join(class, &p.name), ty);
            } else {
                self.class_values.push((p.name, ty));
            }
        }
        self.within(scope, index, |walk| walk.annotations(node, index));
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.take_parameters(node, index, false);
        });
        index
    }

    /// Make the constructor's parameters visible in the current scope, where Kotlin does so.
    fn see_class_values(&mut self) {
        for (name, ty) in self.class_values.clone() {
            self.f.bind(self.name(&name), ty);
        }
    }

    /// Record an `init` block. It is named like a constructor, since it runs with each one.
    ///
    /// Args:
    /// - `node`: `CLASS_INITIALIZER`.
    fn initializer(&mut self, node: Node) {
        let block = self.t.child(node, Kind::BLOCK);
        let index = self.declare(node, self.name("constructor"), "method", block);
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.see_class_values();
            walk.children(node);
        });
    }

    /// Record a secondary constructor and the constructor it calls first.
    ///
    /// Args:
    /// - `node`: `SECONDARY_CONSTRUCTOR`.
    fn secondary_constructor(&mut self, node: Node) {
        let block = self.t.child(node, Kind::BLOCK);
        let index = self.declare(node, self.name("constructor"), "method", block);
        self.annotations(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.take_parameters(node, index, false);
            let call = walk.t.child(node, Kind::CONSTRUCTOR_DELEGATION_CALL);
            // Without a written call the node is there, but empty.
            let call = call.filter(|&call| !walk.t.text(call).is_empty());
            if let Some(call) = call {
                let callee = walk.t.child(call, Kind::CONSTRUCTOR_DELEGATION_REFERENCE);
                let callee = callee.map_or("", |callee| walk.t.text(callee));
                if let Some(args) = walk.t.child(call, Kind::VALUE_ARGUMENT_LIST) {
                    let values = walk.arguments(args);
                    walk.site(walk.t.range(call), SiteKind::Call, callee, values);
                    walk.f.sites.last_mut().unwrap().access = Access::New;
                    walk.given_arguments(args, "");
                }
            }
            if let Some(block) = block {
                walk.children(block);
            }
        });
    }

    /// Record an enum entry as an object of a class derived from the enum.
    ///
    /// Args:
    /// - `node`: `ENUM_ENTRY`.
    fn enum_entry(&mut self, node: Node) {
        let Some(name) = self.t.child(node, Kind::IDENTIFIER) else {
            return;
        };
        let mut range = self.t.range(name);
        let name = identifier(self.t.text(name));
        let body = self.t.child(node, Kind::CLASS_BODY);
        let class = self.f.scope_name(self.scope).to_owned();
        let base = class.rsplit('.').next().unwrap_or(&class).to_owned();
        let index = self.declare(node, self.name(&name), "class", body);
        self.f.units[index].bases = vec![base.clone()];
        self.f.units[index].is_static = true;
        self.f.units[index].declared.is_object = true;
        self.f.units[index].declared.is_entry = true;
        self.annotations(node, index);
        let entry = self
            .t
            .child(node, Kind::INITIALIZER_LIST)
            .and_then(|list| self.t.child(list, Kind::SUPER_TYPE_CALL_ENTRY));
        let args = entry.and_then(|entry| self.t.child(entry, Kind::VALUE_ARGUMENT_LIST));
        if let Some(args) = args {
            range.end = self.t.range(args).end;
        }
        self.within(self.scope, index, |walk| {
            let values = args.map_or_else(Vec::new, |args| walk.arguments(args));
            walk.site(range, SiteKind::Call, &base, values);
            if let Some(args) = args {
                walk.given_arguments(args, &base);
            }
        });
        if let Some(body) = body {
            self.within(Scope::Unit(index as u32), index, |walk| {
                for member in walk.t.children(body).collect::<Vec<_>>() {
                    walk.in_class = true;
                    walk.visit(member);
                }
            });
        }
    }

    /// Record a property or a local variable.
    ///
    /// A property becomes a unit if it runs code when it is read, or if another class can
    /// supply it: with an accessor, a delegate, a receiver, or without a value in a class, unless
    /// it is `lateinit`. So does each property at the top level. Other members are fields of
    /// their class.
    ///
    /// Args:
    /// - `node`: `PROPERTY`.
    fn property(&mut self, node: Node) {
        let Some(name) = self.t.child(node, Kind::IDENTIFIER) else {
            return self.children(node);
        };
        let name = identifier(self.t.text(name));
        let modifiers = self.modifiers(node);
        let declared = self
            .t
            .after(node, Kind::COLON)
            .map_or_else(String::new, |ty| self.ty(ty));
        let value = self.t.after(node, Kind::EQ);
        let delegate = self.t.child(node, Kind::PROPERTY_DELEGATE);
        let receiver = self.receiver_type(node);
        let accessors: Vec<Node> = self
            .t
            .children(node)
            .filter(|&child| self.t.kind(child) == Kind::PROPERTY_ACCESSOR)
            .filter(|&a| {
                self.t.child(a, Kind::BLOCK).is_some() || self.t.child(a, Kind::EQ).is_some()
            })
            .collect();
        let is_top = self.scope == Scope::Unit(0);
        let missing = self.in_class
            && value.is_none()
            && delegate.is_none()
            && accessors.is_empty()
            && !modifiers.contains(&Kind::LATEINIT_KEYWORD);
        let is_unit = is_top
            || self.in_class
                && (missing || delegate.is_some() || receiver.is_some() || !accessors.is_empty());
        if !is_unit {
            return self.variable(node, &name, &declared, value.or(delegate));
        }
        let body = value.or(delegate).or(accessors.first().copied());
        let index = self.declare(node, self.name(&name), "get", body);
        let unit = &mut self.f.units[index];
        unit.declared.overrides = modifiers.contains(&Kind::OVERRIDE_KEYWORD);
        unit.declared.is_abstract = missing;
        unit.declared.file_private =
            is_top && (self.is_script || modifiers.contains(&Kind::PRIVATE_KEYWORD));
        unit.declared.receiver = receiver.clone();
        let own_name = unit.name.clone();
        self.annotations(node, index);
        let in_class = self.in_class;
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.type_parameters(node, &own_name);
            walk.context_parameters(node);
            if let Some(receiver) = receiver {
                walk.f.bind(walk.name("this"), receiver);
            }
            // `field` is the stored value, also for the accessors.
            let mut stored = String::new();
            if in_class && !walk.class_values.is_empty() {
                // The value sees the constructor's parameters. The accessors do not.
                walk.block("value", |walk| {
                    walk.see_class_values();
                    stored = walk.given_value(value, delegate, &declared);
                    stored = walk.deferred(&stored);
                });
            } else {
                stored = walk.given_value(value, delegate, &declared);
                stored = walk.deferred(&stored);
            }
            if !declared.is_empty() {
                stored.clone_from(&declared);
            }
            walk.f.bind(walk.name("field"), stored.clone());
            let mut returned = "field".to_owned();
            for accessor in accessors {
                if walk.t.child(accessor, Kind::GET_KEYWORD).is_some() {
                    walk.children(accessor);
                    if let Some(result) = walk.t.after(accessor, Kind::EQ) {
                        returned = walk.value(result);
                    }
                } else {
                    walk.setter(accessor, &own_name, &stored);
                }
            }
            let unit = &mut walk.f.units[index];
            if declared.is_empty() {
                unit.declared.returned = Some(returned);
            } else {
                unit.returns = declared;
            }
        });
    }

    /// Turn a normalized type or value into an entry for [`Facts::bind`].
    ///
    /// Args:
    /// - `text`: What [`Walk::ty`] or [`Walk::value`] returned.
    ///
    /// Returns:
    /// A deferred expression of the current scope. A type stays a type inside `as[...]`.
    fn deferred(&self, text: &str) -> String {
        format!("={}\0{text}", self.f.scope_name(self.scope))
    }

    /// Visit the value of a property or variable.
    ///
    /// Args:
    /// - `value`: Expression after `=`.
    /// - `delegate`: `PROPERTY_DELEGATE`.
    /// - `declared`: Declared type, empty without one.
    ///
    /// Returns:
    /// The normalized value, `?` without one.
    fn given_value(
        &mut self,
        value: Option<Node>,
        delegate: Option<Node>,
        declared: &str,
    ) -> String {
        if let Some(value) = value {
            self.value_given(value, declared);
            return self.value(value);
        }
        let Some(object) = delegate.and_then(|delegate| self.t.expression(delegate)) else {
            return "?".into();
        };
        self.visit(object);
        let given = self.value(object);
        for operator in ["provideDelegate", "getValue", "setValue"] {
            let call = join(&given, operator);
            let args = vec!["?".into(); if operator == "setValue" { 3 } else { 2 }];
            self.site(self.t.range(object), SiteKind::Implicit, &call, args);
        }
        // `by lazy { Repository() }`: the library's `lazy` gives what the literal returns.
        // The name can also be another function, so the type stays open.
        let literal = self
            .t
            .child(object, Kind::LAMBDA_ARGUMENT)
            .filter(|_| given.starts_with("lazy("))
            .and_then(|argument| self.t.expression(argument))
            .and_then(|literal| self.only_statement(literal));
        literal.map_or_else(
            || "?".into(),
            |value| format!("when[{},?]", self.value(value)),
        )
    }

    /// Record a local variable, or a member that is a plain field of its class.
    ///
    /// Args:
    /// - `node`: `PROPERTY`.
    /// - `name`: Bare name.
    /// - `declared`: Declared type, empty without one.
    /// - `value`: Expression after `=`, or the delegate.
    fn variable(&mut self, node: Node, name: &str, declared: &str, value: Option<Node>) {
        let mut key = self.name(name);
        let delegate = value.filter(|&v| self.t.kind(v) == Kind::PROPERTY_DELEGATE);
        let value = value.filter(|_| delegate.is_none());
        if let Some(list) = self.t.child(node, Kind::MODIFIER_LIST) {
            self.children(list);
        }
        let mut entry = String::new();
        if self.in_class {
            // The initializer sees the constructor's parameters, which methods do not.
            self.block(name, |walk| {
                walk.see_class_values();
                entry = walk.given_value(value, delegate, declared);
                entry = walk.deferred(&entry);
            });
        } else {
            entry = self.given_value(value, delegate, declared);
            entry = self.deferred(&entry);
            key = self.new_variable(name);
        }
        let entry = if declared.is_empty() {
            entry
        } else {
            declared.to_owned()
        };
        self.f.bind(key, entry);
    }

    /// Declare a local variable.
    ///
    /// If the scope has used the name already, for something from farther out, the rest of the
    /// block becomes a scope of its own: `val token = token()` calls a function, and only the
    /// lines after it see the variable.
    ///
    /// Args:
    /// - `name`: Bare name.
    ///
    /// Returns:
    /// File-local name of the variable.
    fn new_variable(&mut self, name: &str) -> String {
        let scope = self.name("");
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
        if used && !scope.is_empty() {
            self.scope = self.f.local_scope(&scope, name, LocalKind::Block);
        }
        self.name(name)
    }

    /// Record a setter as a unit inside its property's.
    ///
    /// Args:
    /// - `node`: `PROPERTY_ACCESSOR` with a body.
    /// - `name`: File-local name of the property.
    /// - `entry`: Type or deferred value of the property.
    fn setter(&mut self, node: Node, name: &str, entry: &str) {
        let body = self
            .t
            .child(node, Kind::BLOCK)
            .or_else(|| self.t.child(node, Kind::EQ));
        let index = self.declare(node, name.to_owned(), "set", body);
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.f.bind(walk.name("field"), entry.into());
            for p in walk.parameters(node) {
                walk.f.bind(walk.name(&p.name), entry.into());
                walk.f.units[index].params.push((p.name, String::new()));
            }
            walk.children(node);
        });
    }

    /// Record a declaration that takes a value apart: `val (a, b) = pair`.
    ///
    /// Args:
    /// - `node`: `DESTRUCTURING_DECLARATION` with a value.
    fn destructuring(&mut self, node: Node) {
        let Some(value) = self.t.after(node, Kind::EQ) else {
            return;
        };
        self.visit(value);
        let value = self.value(value);
        let origin = self.name("");
        self.take_apart(node, &origin, &value);
    }

    /// Bind the names of a pattern to the parts of a value, and record how each part is read: by
    /// a call of a `component` function, or by the property that `(val name = field)` names.
    ///
    /// Args:
    /// - `node`: `DESTRUCTURING_DECLARATION`.
    /// - `origin`: File-local scope in which `value` is written.
    /// - `value`: Normalized expression of the value.
    fn take_apart(&mut self, node: Node, origin: &str, value: &str) {
        let entries: Vec<Node> = self
            .t
            .children(node)
            .filter(|&e| self.t.kind(e) == Kind::DESTRUCTURING_DECLARATION_ENTRY)
            .collect();
        for (i, entry) in entries.into_iter().enumerate() {
            let Some(name) = self.t.child(entry, Kind::IDENTIFIER) else {
                continue;
            };
            let name = identifier(self.t.text(name));
            // `(val name = field)` and `(val field)` take a property by its name. `[val name]`
            // takes the next component.
            let field = self.t.after(entry, Kind::EQ);
            let by_name = self.t.child(node, Kind::LPAR).is_some()
                && (field.is_some()
                    || self.t.child(entry, Kind::VAL_KEYWORD).is_some()
                    || self.t.child(entry, Kind::VAR_KEYWORD).is_some());
            if name == "_" && !by_name {
                continue;
            }
            let (kind, part, given) = if by_name {
                let field = field.map_or_else(|| name.clone(), |field| self.value(field));
                // The parentheses end a `#0`, the parameter of a function literal.
                let part = format!("({value}).{field}");
                (SiteKind::Read, part.clone(), part)
            } else {
                let call = join(value, &format!("component{}", i + 1));
                (SiteKind::Implicit, call, format!("{value}#{i}"))
            };
            let ty = match self.t.child(entry, Kind::TYPE_REFERENCE) {
                Some(ty) => self.ty(ty),
                None => format!("={origin}\0{given}"),
            };
            if name != "_" {
                let key = self.new_variable(&name);
                self.f.bind(key, ty);
            }
            self.site(self.t.range(entry), kind, &part, vec![]);
        }
    }

    // ---- expressions ----

    /// Visit a function literal and record where it is used.
    ///
    /// Args:
    /// - `node`: `LAMBDA_EXPRESSION`.
    /// - `label`: Name for its scope.
    /// - `callee`: Call it is passed to, empty without one.
    /// - `args`: Normalized arguments of that call.
    /// - `expected`: Declared type it is given to.
    fn literal(
        &mut self,
        node: Node,
        label: &str,
        callee: &str,
        args: Vec<String>,
        expected: &str,
    ) {
        let around = self.name("");
        let scope = self.f.local_scope(&around, label, LocalKind::Function);
        self.within(scope, self.owner, |walk| {
            let own = walk.name("");
            walk.literals.insert(node, own.clone());
            walk.scoping.literals.insert(
                own.clone(),
                FunctionLiteral {
                    callee: callee.into(),
                    args,
                    expected: expected.into(),
                    parameters: 1,
                    result: "?".into(),
                },
            );
            let Some(function) = walk.t.child(node, Kind::FUNCTION_LITERAL) else {
                return;
            };
            let has_arrow = walk.t.child(function, Kind::ARROW).is_some();
            if !has_arrow {
                walk.f.bind(join(&own, "it"), format!("={own}\0#it"));
            }
            let list = walk.t.child(function, Kind::VALUE_PARAMETER_LIST);
            let parameters: Vec<Node> = list
                .into_iter()
                .flat_map(|list| walk.t.children(list))
                .filter(|&p| walk.t.kind(p) == Kind::VALUE_PARAMETER)
                .collect();
            if let Some(literal) = walk.scoping.literals.get_mut(&own) {
                literal.parameters = parameters.len().max(1);
            }
            for (i, p) in parameters.into_iter().enumerate() {
                walk.pattern(p, &own, &format!("#{i}"));
            }
            if let Some(body) = walk.t.child(function, Kind::BLOCK) {
                walk.children(body);
                let result = walk.result(body);
                walk.scoping.literals.get_mut(&own).unwrap().result = result;
            }
        });
    }

    /// Write what a function literal returns.
    ///
    /// Args:
    /// - `body`: Its `BLOCK`. The current scope has to be the literal's.
    ///
    /// Returns:
    /// The value of the last statement, together with `?` if the literal can return earlier.
    fn result(&self, body: Node) -> String {
        let last = self
            .t
            .children(body)
            .rfind(|&s| self.t.kind(s) != Kind::SEMICOLON);
        let value = last.map_or_else(|| "?".into(), |last| self.value(last));
        if self.t.contains(body, Kind::RETURN) {
            return format!("when[{value},?]");
        }
        value
    }

    /// Bind the parameter of a function literal or loop, which can take its value apart.
    ///
    /// Args:
    /// - `node`: `VALUE_PARAMETER`.
    /// - `origin`: File-local scope in which `value` is written.
    /// - `value`: Normalized expression of the value.
    fn pattern(&mut self, node: Node, origin: &str, value: &str) {
        if let Some(parts) = self.t.child(node, Kind::DESTRUCTURING_DECLARATION) {
            self.take_apart(parts, origin, value);
        } else if let Some(name) = self.t.child(node, Kind::IDENTIFIER) {
            let ty = match self.t.child(node, Kind::TYPE_REFERENCE) {
                Some(ty) => self.ty(ty),
                None => format!("={origin}\0{value}"),
            };
            let key = self.name(&identifier(self.t.text(name)));
            self.f.bind(key, ty);
        }
    }

    /// Visit a `for` loop.
    ///
    /// Args:
    /// - `node`: `FOR`.
    fn for_loop(&mut self, node: Node) {
        let range = self
            .t
            .child(node, Kind::LOOP_RANGE)
            .and_then(|range| self.t.expression(range));
        if let Some(range) = range {
            self.visit(range);
        }
        let origin = self.name("");
        self.block("for", |walk| {
            if let (Some(range), Some(parameter)) =
                (range, walk.t.child(node, Kind::VALUE_PARAMETER))
            {
                let value = format!("{}#iter", walk.value(range));
                walk.pattern(parameter, &origin, &value);
            }
            if let Some(body) = walk.t.child(node, Kind::BODY) {
                walk.children(body);
            }
        });
    }

    /// Visit a `when`. Each entry gets a scope in which a type it checks for narrows the
    /// subject.
    ///
    /// Args:
    /// - `node`: `WHEN`.
    fn when(&mut self, node: Node) {
        self.block("when", |walk| {
            let subject = walk.t.after(node, Kind::LPAR);
            if let Some(subject) = subject {
                walk.visit(subject);
            }
            let subject = subject.map(|subject| match walk.t.kind(subject) {
                Kind::PROPERTY => {
                    let name = walk.t.child(subject, Kind::IDENTIFIER);
                    name.map_or_else(|| "?".into(), |name| identifier(walk.t.text(name)))
                }
                _ => walk.value(subject),
            });
            for entry in walk.t.children(node).collect::<Vec<_>>() {
                if walk.t.kind(entry) == Kind::WHEN_ENTRY {
                    walk.block("case", |walk| walk.when_entry(entry, subject.as_deref()));
                }
            }
        });
    }

    /// Visit one entry of a `when` in its own scope.
    ///
    /// Args:
    /// - `node`: `WHEN_ENTRY`.
    /// - `subject`: Normalized expression in the parentheses of the `when`, if it has one.
    fn when_entry(&mut self, node: Node, subject: Option<&str>) {
        for child in self.t.children(node).collect::<Vec<_>>() {
            match self.t.kind(child) {
                Kind::WHEN_CONDITION_IS_PATTERN => {
                    if let Some(ty) = self.t.child(child, Kind::TYPE_REFERENCE) {
                        let ty = self.ty(ty);
                        let class = ty.split('[').next().unwrap_or(&ty);
                        self.site(self.t.range(child), SiteKind::Reference, class, vec![]);
                        if let Some(subject) = subject {
                            self.narrow_to(subject, &ty);
                        }
                    }
                }
                Kind::WHEN_CONDITION_IN_RANGE => {
                    if let Some(range) = self.t.expression(child) {
                        let call = join(&self.value(range), "contains");
                        let args = vec![subject.unwrap_or("?").to_owned()];
                        self.site(self.t.range(child), SiteKind::Implicit, &call, args);
                        self.visit(range);
                    }
                }
                _ => self.visit(child),
            }
        }
    }

    /// Record that a value has another type from here on, as a check or cast proves it.
    ///
    /// Codalu does not follow the control flow. The type is added to those the value has in
    /// the scope of the check, also where the check failed.
    ///
    /// Args:
    /// - `value`: The checked expression.
    /// - `ty`: `TYPE_REFERENCE`.
    fn narrow(&mut self, value: Node, ty: Node) {
        let (value, ty) = (self.value(value), self.ty(ty));
        self.narrow_to(&value, &ty);
    }

    /// Add a type to a value that keeps its type while it is not assigned.
    ///
    /// Args:
    /// - `value`: Normalized expression; everything but a dotted name is left alone.
    /// - `ty`: Normalized type.
    fn narrow_to(&mut self, value: &str, ty: &str) {
        let stable = value
            .chars()
            .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.' | '@'));
        if !stable || value.is_empty() {
            return;
        }
        let scope = self.f.scope_name(self.scope);
        let key = join(scope, value);
        if !self.f.types.contains_key(&key) {
            let around = scope.rsplit_once('.').map_or("", |p| p.0);
            let outer = format!("={around}\0{value}");
            self.f.bind(key.clone(), outer);
        }
        self.f.bind(key, ty.to_owned());
    }

    /// Visit `x is T`.
    ///
    /// Args:
    /// - `node`: `IS_EXPRESSION`.
    fn type_check(&mut self, node: Node) {
        let Some(value) = self.t.expression(node) else {
            return;
        };
        self.visit(value);
        if let Some(ty) = self.t.child(node, Kind::TYPE_REFERENCE) {
            let class = self.ty(ty);
            let class = class.split('[').next().unwrap_or(&class);
            self.site(self.t.range(ty), SiteKind::Reference, class, vec![]);
            self.narrow(value, ty);
        }
    }

    /// Record a bare name that is read, written or used to reach a member.
    ///
    /// Args:
    /// - `node`: `REFERENCE_EXPRESSION`.
    /// - `kind`: The kind of use.
    fn read(&mut self, node: Node, kind: SiteKind) {
        let name = self.value(node);
        self.site(self.t.range(node), kind, &name, vec![]);
    }

    /// Visit the value that a member is reached through.
    ///
    /// Args:
    /// - `node`: The expression before the dot.
    fn receiver(&mut self, node: Node) {
        if self.t.kind(node) == Kind::REFERENCE_EXPRESSION {
            self.read(node, SiteKind::Receiver);
        } else {
            self.visit(node);
        }
    }

    /// Visit `a.b` or `a?.b()`.
    ///
    /// Args:
    /// - `node`: `DOT_QUALIFIED_EXPRESSION` or `SAFE_ACCESS_EXPRESSION`.
    fn member(&mut self, node: Node) {
        let mut parts = self.t.children(node);
        let (Some(left), Some(right)) = (parts.next(), parts.next_back()) else {
            return;
        };
        if self.t.kind(right) == Kind::CALL_EXPRESSION {
            self.call(right, Some((node, left)));
            return;
        }
        self.receiver(left);
        if self.t.kind(right) == Kind::REFERENCE_EXPRESSION {
            let expr = self.value(node);
            self.site(self.t.range(node), SiteKind::Read, &expr, vec![]);
        } else {
            self.visit(right);
        }
    }

    /// Record a call and visit its receiver and arguments.
    ///
    /// Args:
    /// - `node`: `CALL_EXPRESSION`.
    /// - `on`: The whole expression with the receiver, and the receiver, for a member call.
    fn call(&mut self, node: Node, on: Option<(Node, Node)>) {
        let Some(callee) = self.t.expression(node) else {
            return self.children(node);
        };
        let whole = on.map_or(node, |(whole, _)| whole);
        let named = self.t.kind(callee) == Kind::REFERENCE_EXPRESSION;
        // The receiver comes first, because its value names the function literals inside it.
        if let Some((_, receiver)) = on {
            self.receiver(receiver);
        }
        let receiver = on.map_or_else(String::new, |(_, receiver)| self.value(receiver));
        let expr = join(&receiver, &self.value(callee));
        let args = self.arguments(node);
        self.site(self.t.range(whole), SiteKind::Call, &expr, args);
        if !named {
            self.visit(callee);
        }
        if expr == "contract" && self.t.contains(node, Kind::IS_EXPRESSION) {
            // Callers of this function rely on a type check that is only described here.
            let line = self.t.line(node);
            self.f
                .gaps
                .push(format!("contract that narrows a type at line {line}"));
        }
        self.given_arguments(node, &expr);
    }

    /// Visit the arguments of a call.
    ///
    /// Args:
    /// - `node`: `CALL_EXPRESSION` or `VALUE_ARGUMENT_LIST`.
    /// - `callee`: Normalized callee, empty if it is not known.
    fn given_arguments(&mut self, node: Node, callee: &str) {
        let nodes = self.argument_nodes(node);
        let values: Vec<Node> = nodes.iter().filter_map(|&n| self.t.expression(n)).collect();
        let first = values
            .first()
            .filter(|&&value| self.t.kind(value) != Kind::LAMBDA_EXPRESSION)
            .copied();
        let args = self.arguments(node);
        let name = callee.rsplit('.').next().unwrap_or(callee);
        // `test("adds a row") { }`: the title tells one block of a test file from the next.
        let title = first
            .filter(|&first| self.t.kind(first) == Kind::STRING_TEMPLATE)
            .map(|first| format!("-{}", self.t.text(first).replace(' ', "_")));
        let label = format!("{name}{}", title.unwrap_or_default());
        for value in values {
            let mut value = value;
            // `run@{ }` and `run { }` alike.
            while matches!(
                self.t.kind(value),
                Kind::LABELED_EXPRESSION | Kind::ANNOTATED_EXPRESSION
            ) && let Some(inner) = self.t.expression(value)
            {
                value = inner;
            }
            if self.t.kind(value) == Kind::LAMBDA_EXPRESSION && !callee.is_empty() {
                self.literal(value, &label, callee, args.clone(), "");
            } else {
                self.visit(value);
            }
        }
    }

    /// Visit `::f`, `value::member` or `Type::member`.
    ///
    /// Args:
    /// - `node`: `CALLABLE_REFERENCE_EXPRESSION`.
    fn callable_reference(&mut self, node: Node) {
        let Some(name) = self.t.after(node, Kind::COLONCOLON) else {
            return;
        };
        let left = self
            .t
            .children(node)
            .next()
            .filter(|&left| self.t.kind(left) != Kind::COLONCOLON);
        let receiver = match left {
            Some(left) if self.t.kind(left) == Kind::TYPE_REFERENCE => {
                format!("as[{}]", self.ty(left))
            }
            Some(left) => self.value(left),
            None => String::new(),
        };
        let expr = join(&receiver, &self.value(name));
        self.site(self.t.range(node), SiteKind::Reference, &expr, vec![]);
        if let Some(left) = left {
            self.receiver(left);
        }
    }

    /// Check whether an expression is a name or names with dots between them.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// False for a path with a call, `this` or any other expression in it.
    fn is_path(&self, node: Node) -> bool {
        match self.t.kind(node) {
            Kind::REFERENCE_EXPRESSION => true,
            Kind::DOT_QUALIFIED_EXPRESSION => {
                let mut parts = self.t.children(node);
                parts.all(|part| self.t.kind(part) == Kind::DOT || self.is_path(part))
            }
            _ => false,
        }
    }

    /// Record the class or value before `::class`.
    ///
    /// A name or a dotted path of names becomes one reference. Any other expression is visited.
    ///
    /// Args:
    /// - `node`: Expression before the colons.
    fn type_use(&mut self, node: Node) {
        if self.is_path(node) {
            let name = self.value(node);
            self.site(self.t.range(node), SiteKind::Reference, &name, vec![]);
        } else {
            self.visit(node);
        }
    }

    /// Record the function that `value[index]` calls.
    ///
    /// Args:
    /// - `whole`: Expression to report as the place.
    /// - `node`: `ARRAY_ACCESS_EXPRESSION`.
    /// - `name`: `get` or `set`.
    /// - `value`: Normalized value that is stored.
    fn indexed_call(&mut self, whole: Node, node: Node, name: &str, value: Option<String>) {
        let indices = self.t.child(node, Kind::INDICES);
        let indices = indices.into_iter().flat_map(|list| self.t.children(list));
        let is_sign = |kind| matches!(kind, Kind::LBRACKET | Kind::RBRACKET | Kind::COMMA);
        let args = indices
            .filter(|&i| !is_sign(self.t.kind(i)))
            .map(|i| self.value(i));
        let args = args.chain(value).collect();
        if let Some(operand) = self.t.expression(node) {
            self.operator_call(whole, operand, name, args);
        }
    }

    /// Record a call of an operator function, except for the sign of a number such as `-1`.
    ///
    /// A number has its own `unaryMinus` and `unaryPlus`, which come before every extension.
    /// Any other operator on a constant can be an extension of the project: `2.0 * vector`.
    ///
    /// Args:
    /// - `whole`: Expression to report as the place.
    /// - `operand`: Value the function is called on.
    /// - `name`: Name of the function.
    /// - `args`: Normalized arguments.
    fn operator_call(&mut self, whole: Node, operand: Node, name: &str, args: Vec<String>) {
        if args.is_empty() && text::is_number(self.t.kind(operand)) {
            return;
        }
        let call = join(&self.value(operand), name);
        self.site(self.t.range(whole), SiteKind::Implicit, &call, args);
    }

    /// Visit an expression with an operator between two operands.
    ///
    /// Args:
    /// - `node`: `BINARY_EXPRESSION`.
    fn binary(&mut self, node: Node) {
        let mut parts = self.t.children(node);
        let (Some(left), Some(operation), Some(right)) = (parts.next(), parts.next(), parts.next())
        else {
            return self.children(node);
        };
        let token = self.t.children(operation).next().unwrap_or(operation);
        let token_kind = self.t.kind(token);
        if token_kind == Kind::EQ {
            self.assign(node, left, Some(right));
            self.visit(right);
            return;
        }
        if let Some((assigning, plain)) = text::assigning_operator(token_kind) {
            let args = vec![self.value(right)];
            self.operator_call(node, left, assigning, args.clone());
            self.operator_call(node, left, plain, args);
            self.visit(left);
            self.assign(node, left, None);
            self.visit(right);
            return;
        }
        // The left side is what a function is called on, except in `a && b`, `a == b` and such.
        let operator = text::binary_operator(token_kind);
        let is_test = matches!(token_kind, Kind::IN_KEYWORD | Kind::NOT_IN);
        if operator.is_some() || is_test || token_kind == Kind::IDENTIFIER {
            self.receiver(left);
        } else {
            self.visit(left);
        }
        self.visit(right);
        if token_kind == Kind::IDENTIFIER {
            let call = join(&self.value(left), &identifier(self.t.text(token)));
            let args = vec![self.value(right)];
            self.site(self.t.range(node), SiteKind::Call, &call, args);
        } else if is_test {
            self.operator_call(node, right, "contains", vec![self.value(left)]);
        } else if let Some(name) = operator {
            self.operator_call(node, left, name, vec![self.value(right)]);
        }
    }

    /// Record what an assignment writes, and visit what is evaluated for it.
    ///
    /// Args:
    /// - `whole`: The assignment.
    /// - `target`: Left side.
    /// - `value`: Right side. `None` if the left side was visited already.
    fn assign(&mut self, whole: Node, target: Node, value: Option<Node>) {
        match self.t.kind(target) {
            Kind::REFERENCE_EXPRESSION => self.read(target, SiteKind::Write),
            Kind::DOT_QUALIFIED_EXPRESSION | Kind::SAFE_ACCESS_EXPRESSION => {
                let expr = self.value(target);
                self.site(self.t.range(target), SiteKind::Write, &expr, vec![]);
                if let Some(left) = self.t.expression(target).filter(|_| value.is_some()) {
                    self.receiver(left);
                }
            }
            Kind::ARRAY_ACCESS_EXPRESSION => {
                let given = value.map_or_else(|| "?".into(), |value| self.value(value));
                self.indexed_call(whole, target, "set", Some(given));
                if value.is_some() {
                    self.children(target);
                }
            }
            _ => {
                if let Some(inner) = self.t.expression(target) {
                    self.assign(whole, inner, value);
                }
            }
        }
    }

    /// Visit an expression with an operator before or after its operand.
    ///
    /// Args:
    /// - `node`: `PREFIX_EXPRESSION` or `POSTFIX_EXPRESSION`.
    fn unary(&mut self, node: Node) {
        let Some(operand) = self.t.expression(node) else {
            return;
        };
        let token = self
            .t
            .child(node, Kind::OPERATION_REFERENCE)
            .and_then(|operation| self.t.children(operation).next())
            .map(|token| self.t.kind(token));
        if let Some(name) = token.and_then(text::unary_operator) {
            self.operator_call(node, operand, name, vec![]);
            if matches!(name, "inc" | "dec") {
                self.assign(node, operand, None);
            }
        }
        self.visit(operand);
    }

    /// Visit the expressions in a string, and record a string that may be a qualified name.
    ///
    /// Args:
    /// - `node`: `STRING_TEMPLATE`.
    fn string(&mut self, node: Node) {
        let text = self.t.text(node).trim_matches('"');
        let is_name = text.contains('.')
            && text
                .split('.')
                .all(|part| part.starts_with(|c: char| c.is_alphabetic() || c == '_'))
            && text
                .chars()
                .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.'));
        if is_name {
            self.site(self.t.range(node), SiteKind::NameInText, text, vec![]);
        }
        self.children(node);
    }
}
