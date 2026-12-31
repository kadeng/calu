//! Walk one Java file and record its units, uses, imports and types.
//!
//! The walk visits every node. A kind of node without a rule of its own is passed through to
//! its children, so that a call inside it is never lost.

mod text;

use crate::library;
use codalu_core::jvm::{accessor_property, is_platform_type};
use codalu_core::{
    Access, CallShape, Facts, FunctionLiteral, LocalKind, Scope, Scoping, SiteKind, Unit,
    Visibility, join,
};
use codalu_tree::{Node, field, named, of_kind, with_tree};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use text::class_name;

/// Extract the facts of one Java file.
///
/// Args:
/// - `text`: Decoded source without a byte order mark, shorter than 4 GiB.
///
/// Returns:
/// The file's facts. For a file with a syntax error, or one that nests too deeply,
/// [`Facts::broken`] with the reason. The package is known in the first case.
pub fn extract(text: &str) -> Facts {
    let language = tree_sitter_java::LANGUAGE.into();
    let facts = with_tree(&language, text, |root, problem| {
        let mut walk = Walk {
            source: text,
            f: Facts::new(text),
            scoping: Scoping {
                package: String::new(),
                inner_packages: BTreeSet::new(),
                shared_imports: vec![],
                companions: BTreeMap::new(),
                delegates: BTreeMap::new(),
                generated: BTreeMap::new(),
                literals: BTreeMap::new(),
                library: library::call,
                library_property: |_, name| library::property(name),
                function_type: |name, _| library::function_type(name).map(str::to_owned),
                implicit_package: library::implicit_package,
                supertypes: library::supertypes,
                is_final: library::is_final,
                is_platform_type,
                nearest_call: true,
                separate_names: true,
            },
            owner: 0,
            scope: Scope::Unit(0),
            in_class: false,
            returns: String::new(),
            classes: HashMap::new(),
            literals: HashMap::new(),
        };
        let header = named(root).find(|node| node.kind() == "package_declaration");
        let name = header.and_then(|header| named(header).last());
        walk.scoping.package = name.map_or_else(String::new, |name| walk.path(name));
        if let Some(problem) = problem {
            let line = text[..problem.offset as usize].matches('\n').count() + 1;
            let mut facts = Facts::broken(text, format!("{} at line {line}", problem.message));
            facts.scoping = Some(walk.scoping);
            return facts;
        }
        walk.children(root);
        walk.f.scoping = Some(walk.scoping);
        walk.f.finish(text)
    });
    facts.unwrap_or_else(|problem| Facts::broken(text, problem.message))
}

/// A parameter of a method, a constructor or a lambda.
struct Parameter<'t> {
    /// The whole node.
    node: Node<'t>,
    /// Name; `_` for one without.
    name: String,
    /// Normalized type, for `String...` the type of one item.
    ty: String,
    /// True for `String...`.
    variadic: bool,
}

/// State of the walk along one file.
struct Walk<'t> {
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
    /// True while the direct members of a class are visited.
    in_class: bool,
    /// Declared result of the method around the place, empty in a lambda.
    returns: String,
    /// Unit names, without the scope around them, of the `new T() { }` expressions visited.
    classes: HashMap<usize, String>,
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
        join(self.f.scope_name(self.scope), name)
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

    /// Visit one node by its kind.
    ///
    /// Args:
    /// - `node`: Any node of the tree.
    fn visit(&mut self, node: Node<'t>) {
        match node.kind() {
            "import_declaration" => self.import(node),
            "class_declaration"
            | "interface_declaration"
            | "enum_declaration"
            | "record_declaration"
            | "annotation_type_declaration" => self.class(node),
            "enum_constant" => self.enum_constant(node),
            "method_declaration" | "annotation_type_element_declaration" => self.method(node),
            "constructor_declaration" | "compact_constructor_declaration" => {
                self.constructor(node);
            }
            "field_declaration" | "constant_declaration" => self.fields(node),
            // An instance initializer runs with each constructor.
            "block" if self.in_class => {
                let index = self.declare(node, self.name("constructor"), "method", Some(node));
                self.within(Scope::Unit(index as u32), index, |walk| walk.children(node));
            }
            "static_initializer" => self.block("static", |walk| walk.children(node)),
            "local_variable_declaration" => self.local_variables(node),
            "marker_annotation" | "annotation" => self.annotation(node),
            "method_invocation" => self.call(node),
            "object_creation_expression" => self.creation(node),
            "explicit_constructor_invocation" => self.constructor_call(node),
            "method_reference" => self.method_reference(node),
            "lambda_expression" => self.lambda(node, "lambda", "", vec![], ""),
            "identifier" => {
                self.site(node, SiteKind::Read, self.text(node), vec![]);
            }
            "field_access" => {
                let expr = self.value(node);
                if !expr.starts_with("this@") {
                    self.receiver(node);
                    self.site(node, SiteKind::Read, &expr, vec![]);
                }
            }
            "assignment_expression" => self.assignment(node),
            "cast_expression" => {
                let ty = field(node, "type").map_or_else(String::new, |ty| self.ty(ty));
                if let Some(value) = field(node, "value") {
                    self.value_given(value, &ty);
                }
            }
            "instanceof_expression" => self.type_check(node),
            "class_literal" => {
                if let Some(ty) = named(node).next() {
                    self.class_use(ty);
                }
            }
            "if_statement" => {
                self.part(node, "condition");
                for (name, label) in [("consequence", "then"), ("alternative", "else")] {
                    if let Some(branch) = field(node, name) {
                        self.block(label, |walk| walk.statement(branch));
                    }
                }
            }
            "enhanced_for_statement" => self.for_each(node),
            "for_statement" => self.block("for", |walk| walk.children(node)),
            "while_statement" | "do_statement" => {
                self.part(node, "condition");
                if let Some(body) = field(node, "body") {
                    self.block("while", |walk| walk.statement(body));
                }
            }
            "try_statement" | "try_with_resources_statement" => self.try_statement(node),
            "catch_clause" => self.catch_clause(node),
            "finally_clause" => self.block("finally", |walk| walk.children(node)),
            "block" => self.block("block", |walk| walk.children(node)),
            "switch_expression" => self.switch(node),
            "return_statement" => {
                if let Some(value) = named(node).next() {
                    let expected = self.returns.clone();
                    self.value_given(value, &expected);
                }
            }
            "string_literal" => self.string(node),
            "provides_module_directive" | "uses_module_directive" => {
                for name in named(node) {
                    let path = self.path(name);
                    self.site(name, SiteKind::Reference, &path, vec![]);
                }
            }
            // A type names a class and does not run it.
            "package_declaration"
            | "requires_module_directive"
            | "exports_module_directive"
            | "opens_module_directive"
            | "superclass"
            | "super_interfaces"
            | "extends_interfaces"
            | "permits"
            | "throws"
            | "type_parameters"
            | "type_arguments"
            | "formal_parameters"
            | "break_statement"
            | "continue_statement"
            | "this"
            | "super" => {}
            kind if kind.ends_with("_type") || kind.ends_with("type_identifier") => {}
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

    /// Record one import.
    ///
    /// Args:
    /// - `node`: `import_declaration`.
    fn import(&mut self, node: Node<'t>) {
        let Some(name) = named(node).next() else {
            return;
        };
        let path = self.path(name);
        let is_star = of_kind(node, "asterisk").next().is_some();
        let (local, path) = if is_star {
            ("*".to_owned(), format!("{path}.*"))
        } else {
            (path.rsplit('.').next().unwrap_or(&path).to_owned(), path)
        };
        self.f.alias(local, path.clone());
        self.site(node, SiteKind::Import, &path, vec![]);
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
        of_kind(node, "modifiers").any(|list| {
            let mut cursor = list.walk();
            list.children(&mut cursor).any(|part| part.kind() == word)
        })
    }

    /// Read which code can name a method or constructor.
    ///
    /// Args:
    /// - `node`: The declaration.
    ///
    /// Returns:
    /// What its modifiers say. Without one the package can, and for a method of an interface
    /// any code.
    fn visibility(&self, node: Node<'t>) -> Visibility {
        let body = node.parent().map_or("", |body| body.kind());
        if self.has(node, "private") {
            Visibility::Class
        } else if self.has(node, "protected") {
            Visibility::Subclasses
        } else if self.has(node, "public")
            || matches!(body, "interface_body" | "annotation_type_body")
        {
            Visibility::Anywhere
        } else {
            Visibility::Package
        }
    }

    /// Check whether a declaration has the annotation `@Override`.
    ///
    /// Args:
    /// - `node`: The declaration.
    ///
    /// Returns:
    /// True if it is written.
    fn overrides(&self, node: Node<'t>) -> bool {
        of_kind(node, "modifiers")
            .flat_map(|list| of_kind(list, "marker_annotation"))
            .any(|mark| {
                let name = field(mark, "name").map(|name| self.path(name));
                matches!(name.as_deref(), Some("Override" | "java.lang.Override"))
            })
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
        while let Some(comment) = before.filter(|c| c.kind().ends_with("_comment")) {
            let text = self.text(comment);
            let is_block = text.starts_with("/**");
            if is_block && start == node.start_byte() || text.starts_with("///") {
                start = comment.start_byte();
            }
            if is_block {
                break;
            }
            before = comment.prev_sibling();
        }
        let doc = self.source[start..node.start_byte()].trim();
        let doc = if doc.starts_with("/**") {
            // An ordinary comment can stand between the documentation and the declaration.
            doc.find("*/").map_or(doc, |end| &doc[..end + 2])
        } else {
            doc
        };
        let end = body.map_or(node.end_byte(), |body| body.start_byte());
        let signature = self.source[node.start_byte()..end].trim();
        let unit = Unit {
            name,
            kind,
            start: start as u32,
            end: node.end_byte() as u32,
            signature: signature.trim_end_matches(';').trim_end().to_owned(),
            doc: text::documentation(doc),
            ..Unit::default()
        };
        self.f.define(unit, self.source)
    }

    /// Visit the annotations of a declaration as uses that belong to its unit.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `unit`: Its unit.
    fn annotations(&mut self, node: Node<'t>, unit: usize) {
        for list in of_kind(node, "modifiers") {
            self.within(self.scope, unit, |walk| walk.children(list));
        }
    }

    /// Record an annotation and the elements it sets.
    ///
    /// Args:
    /// - `node`: `marker_annotation` or `annotation`.
    fn annotation(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return;
        };
        let class = self.path(name);
        self.site(node, SiteKind::Decorate, &class, vec![]);
        for argument in field(node, "arguments").into_iter().flat_map(named) {
            let (key, value) = if argument.kind() == "element_value_pair" {
                let key = field(argument, "key").map_or("value", |key| self.text(key));
                (key, field(argument, "value"))
            } else {
                ("value", Some(argument))
            };
            let element = format!("as[{class}].{key}");
            self.site(argument, SiteKind::Reference, &element, vec![]);
            if let Some(value) = value {
                self.visit(value);
            }
        }
    }

    /// Record the bounds of type parameters in a scope.
    ///
    /// Args:
    /// - `node`: Declaration that can have `type_parameters`.
    /// - `scope`: File-local name of the scope that sees them.
    fn type_parameters(&mut self, node: Node<'t>, scope: &str) {
        for parameter in field(node, "type_parameters").into_iter().flat_map(named) {
            let Some(name) = of_kind(parameter, "type_identifier").next() else {
                continue;
            };
            let bounds: Vec<String> = of_kind(parameter, "type_bound")
                .flat_map(named)
                .map(|bound| self.ty(bound))
                .collect();
            let bound = if bounds.is_empty() {
                "?".into()
            } else {
                bounds.join("|")
            };
            let key = join(scope, self.text(name));
            self.f.type_bounds.insert(key, bound);
        }
    }

    /// Read a parameter list.
    ///
    /// Args:
    /// - `list`: `formal_parameters`, if there are any.
    ///
    /// Returns:
    /// The parameters in order, without the one that only names the type of `this`.
    fn parameters(&self, list: Option<Node<'t>>) -> Vec<Parameter<'t>> {
        let nodes = list.into_iter().flat_map(named);
        nodes
            .filter_map(|node| match node.kind() {
                "formal_parameter" => {
                    let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
                    Some(Parameter {
                        node,
                        name: self.text(field(node, "name")?).to_owned(),
                        ty: self.array(ty, field(node, "dimensions")),
                        variadic: false,
                    })
                }
                "spread_parameter" => {
                    let declarator = of_kind(node, "variable_declarator").next()?;
                    let ty = named(node).find(|part| {
                        !part.kind().ends_with("annotation")
                            && !matches!(part.kind(), "modifiers" | "variable_declarator")
                    });
                    Some(Parameter {
                        node,
                        name: self.text(field(declarator, "name")?).to_owned(),
                        ty: ty.map_or_else(|| "?".into(), |ty| self.ty(ty)),
                        variadic: true,
                    })
                }
                _ => None,
            })
            .collect()
    }

    /// Store the parameters of a method or constructor in its unit and scope.
    ///
    /// Args:
    /// - `list`: `formal_parameters`, if there are any.
    /// - `unit`: The unit. The current scope has to be its own.
    fn take_parameters(&mut self, list: Option<Node<'t>>, unit: usize) {
        let parameters = self.parameters(list);
        let count = parameters.len() as u32;
        let variadic = parameters.iter().any(|p| p.variadic);
        self.f.units[unit].call_shape = Some(CallShape {
            min_pos: count - u32::from(variadic),
            max_pos: (!variadic).then_some(count),
            ..CallShape::default()
        });
        for p in parameters {
            let ty = if p.variadic {
                format!("{}[]", p.ty)
            } else {
                p.ty.clone()
            };
            self.f.bind(self.name(&p.name), ty);
            self.annotations(p.node, unit);
            self.f.units[unit].params.push((p.name, p.ty));
        }
    }

    /// Record a class, interface, enum, record or annotation type with everything in it.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn class(&mut self, node: Node<'t>) {
        let (Some(name), Some(body)) = (field(node, "name"), field(node, "body")) else {
            return self.children(node);
        };
        let kind = node.kind();
        let index = self.declare(node, self.name(self.text(name)), "class", Some(body));
        let mut bases = vec![];
        let superclass = field(node, "superclass");
        let lists = superclass.into_iter().chain(field(node, "interfaces"));
        for list in lists.chain(of_kind(node, "extends_interfaces")) {
            let types = named(list).flat_map(|part| match part.kind() {
                "type_list" => named(part).collect(),
                _ => vec![part],
            });
            bases.extend(types.map(|ty| self.ty(ty)));
        }
        // What the compiler adds. `T extends Enum<T>` can be any enum.
        bases.extend(match kind {
            "enum_declaration" => Some("java.lang.Enum".into()),
            "record_declaration" => Some("java.lang.Record".into()),
            "annotation_type_declaration" => Some("java.lang.annotation.Annotation".into()),
            _ => None,
        });
        let is_closed = self.has(node, "final") || self.has(node, "sealed");
        let is_inner = kind == "class_declaration" && !self.has(node, "static");
        let unit = &mut self.f.units[index];
        unit.bases = bases;
        unit.is_static = self.in_class && !is_inner;
        unit.declared.open =
            matches!(kind, "class_declaration" | "interface_declaration") && !is_closed;
        let class = unit.name.clone();
        self.annotations(node, index);
        self.type_parameters(node, &class);
        if kind == "enum_declaration" {
            let own = self.text(name);
            // The compiler writes these two.
            self.f.bind(join(&class, "values"), format!("fun[{own}[]]"));
            self.f
                .bind(join(&class, "valueOf"), format!("fun[{own},String]"));
        }
        if kind == "record_declaration" {
            self.record_header(node, body, &class);
        }
        self.class_body(body, index, superclass);
    }

    /// Record the members of a class, and that it builds its base class if no constructor of
    /// its own does.
    ///
    /// Args:
    /// - `body`: The body.
    /// - `index`: Unit of the class.
    /// - `superclass`: `superclass`, if one is written.
    fn class_body(&mut self, body: Node<'t>, index: usize, superclass: Option<Node<'t>>) {
        // The members that are declared in a class can be reached through its name.
        let class = self.f.units[index].name.clone();
        self.scoping.companions.insert(class.clone(), class);
        let has_constructor = of_kind(body, "constructor_declaration").next().is_some();
        self.within(Scope::Unit(index as u32), index, |walk| {
            if let Some(superclass) = superclass.filter(|_| !has_constructor) {
                walk.site(superclass, SiteKind::Call, "super", vec![]);
                walk.f.sites.last_mut().unwrap().access = Access::New;
            }
            walk.members(body);
        });
    }

    /// Visit the members of a class.
    ///
    /// Args:
    /// - `body`: The body, or the part of an enum after its constants.
    fn members(&mut self, body: Node<'t>) {
        for member in named(body) {
            self.in_class = true;
            if member.kind() == "enum_body_declarations" {
                self.members(member);
            } else {
                self.visit(member);
            }
        }
    }

    /// Record the constructor and the accessors that the header of a record declares.
    ///
    /// Args:
    /// - `node`: `record_declaration`.
    /// - `body`: Its body.
    /// - `class`: File-local name of the record.
    fn record_header(&mut self, node: Node<'t>, body: Node<'t>, class: &str) {
        let Some(list) = field(node, "parameters") else {
            return;
        };
        let index = self.declare(list, join(class, "constructor"), "method", None);
        self.within(Scope::Unit(index as u32), index, |walk| {
            walk.take_parameters(Some(list), index);
        });
        let constructor = self.f.units[index].name.clone();
        for p in self.parameters(Some(list)) {
            let is_written = of_kind(body, "method_declaration").any(|method| {
                field(method, "name").is_some_and(|name| self.text(name) == p.name)
                    && self.parameters(field(method, "parameters")).is_empty()
            });
            let key = join(class, &p.name);
            if !is_written {
                let generated = &mut self.scoping.generated;
                generated.insert(key.clone(), constructor.clone());
            }
            let ty = if p.variadic {
                format!("{}[]", p.ty)
            } else {
                p.ty
            };
            self.f.bind(key, ty);
        }
    }

    /// Record an enum constant as the only object of a class derived from the enum.
    ///
    /// Args:
    /// - `node`: `enum_constant`.
    fn enum_constant(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return;
        };
        let class = self.name("");
        let base = class.rsplit('.').next().unwrap_or(&class).to_owned();
        let body = field(node, "body");
        let index = self.declare(node, self.name(self.text(name)), "class", body);
        let unit = &mut self.f.units[index];
        unit.bases = vec![base.clone()];
        unit.is_static = true;
        unit.declared.is_object = true;
        unit.declared.is_entry = true;
        self.annotations(node, index);
        self.within(self.scope, index, |walk| {
            let list = field(node, "arguments");
            walk.site(name, SiteKind::Call, &base, walk.arguments(list));
            walk.given_arguments(list, &base);
        });
        if let Some(body) = body {
            self.class_body(body, index, None);
        }
    }

    /// Record a method, or an element of an annotation type.
    ///
    /// Args:
    /// - `node`: The declaration.
    fn method(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return self.children(node);
        };
        let name = self.text(name);
        let body = field(node, "body");
        let kind = if self.in_class { "method" } else { "function" };
        let index = self.declare(node, self.name(name), kind, body);
        let returns = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        let returns = self.array(returns, field(node, "dimensions"));
        let overrides = self.overrides(node);
        let is_fixed = self.has(node, "static") || self.has(node, "private");
        let is_native = self.has(node, "native");
        let visibility = self.visibility(node);
        let parameters = self.parameters(field(node, "parameters"));
        let unit = &mut self.f.units[index];
        unit.returns.clone_from(&returns);
        unit.convention = convention(name, &parameters, overrides);
        unit.declared.overrides = overrides;
        unit.declared.is_abstract = self.in_class && body.is_none() && !is_native;
        unit.declared.is_fixed = is_fixed;
        unit.declared.visibility = visibility;
        // A file without a class around its methods is a program of its own.
        unit.declared.file_private = !self.in_class;
        if self.in_class && !is_fixed {
            unit.declared.property = accessor_property(name, parameters.len());
        }
        self.annotations(node, index);
        self.within(Scope::Unit(index as u32), index, |walk| {
            let scope = walk.name("");
            walk.type_parameters(node, &scope);
            walk.take_parameters(field(node, "parameters"), index);
            walk.part(node, "value");
            if let Some(body) = body {
                let before = std::mem::replace(&mut walk.returns, returns);
                walk.children(body);
                walk.returns = before;
            }
        });
    }

    /// Record a constructor, and that it builds the base class if it doesn't say how.
    ///
    /// Args:
    /// - `node`: `constructor_declaration` or `compact_constructor_declaration`.
    fn constructor(&mut self, node: Node<'t>) {
        let body = field(node, "body");
        let index = self.declare(node, self.name("constructor"), "method", body);
        self.f.units[index].declared.visibility = self.visibility(node);
        self.annotations(node, index);
        // The class body is the parent, and the class the one after it.
        let class = node.parent().and_then(|body| body.parent());
        let superclass = class.and_then(|class| field(class, "superclass"));
        self.within(Scope::Unit(index as u32), index, |walk| {
            let scope = walk.name("");
            walk.type_parameters(node, &scope);
            if node.kind() == "constructor_declaration" {
                walk.take_parameters(field(node, "parameters"), index);
            } else if let Some(header) = class.and_then(|class| field(class, "parameters")) {
                walk.take_parameters(Some(header), index);
            }
            let Some(body) = body else {
                return;
            };
            let calls_other = of_kind(body, "explicit_constructor_invocation").next();
            if let Some(name) = field(node, "name")
                && superclass.is_some()
                && calls_other.is_none()
            {
                walk.site(name, SiteKind::Call, "super", vec![]);
                walk.f.sites.last_mut().unwrap().access = Access::New;
            }
            walk.children(body);
        });
    }

    /// Record `this(1)` or `super(1)` at the start of a constructor.
    ///
    /// Args:
    /// - `node`: `explicit_constructor_invocation`.
    fn constructor_call(&mut self, node: Node<'t>) {
        let callee = field(node, "constructor").map_or("super", |word| self.text(word));
        let list = field(node, "arguments");
        self.part(node, "object");
        self.site(node, SiteKind::Call, callee, self.arguments(list));
        self.f.sites.last_mut().unwrap().access = Access::New;
        self.given_arguments(list, "");
    }

    /// Record the fields of one declaration. They are no units.
    ///
    /// Args:
    /// - `node`: `field_declaration` or `constant_declaration`.
    fn fields(&mut self, node: Node<'t>) {
        self.annotations(node, self.owner);
        let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        for declarator in of_kind(node, "variable_declarator") {
            let Some(name) = field(declarator, "name") else {
                continue;
            };
            let name = self.text(name);
            let ty = self.array(ty.clone(), field(declarator, "dimensions"));
            self.f.bind(self.name(name), ty.clone());
            if let Some(value) = field(declarator, "value") {
                self.block(name, |walk| walk.value_given(value, &ty));
            }
        }
    }

    /// Record the local variables of one declaration.
    ///
    /// Args:
    /// - `node`: `local_variable_declaration`.
    fn local_variables(&mut self, node: Node<'t>) {
        self.annotations(node, self.owner);
        let ty = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
        for declarator in of_kind(node, "variable_declarator") {
            let Some(name) = field(declarator, "name") else {
                continue;
            };
            let ty = self.array(ty.clone(), field(declarator, "dimensions"));
            let value = field(declarator, "value");
            if let Some(value) = value {
                self.value_given(value, &ty);
            }
            let given = value.map_or_else(|| "?".into(), |value| self.value(value));
            self.variable(name, &ty, &given);
        }
    }

    /// Declare a local variable.
    ///
    /// If the scope has used the name already, for a field, the rest of the block becomes a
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

    // ---- statements ----

    /// Visit a loop over the items of a value.
    ///
    /// Args:
    /// - `node`: `enhanced_for_statement`.
    fn for_each(&mut self, node: Node<'t>) {
        self.part(node, "value");
        let value = field(node, "value").map_or_else(|| "?".into(), |value| self.value(value));
        self.block("for", |walk| {
            if let (Some(name), Some(ty)) = (field(node, "name"), field(node, "type")) {
                let ty = walk.array(walk.ty(ty), field(node, "dimensions"));
                walk.variable(name, &ty, &format!("{value}#iter"));
            }
            if let Some(body) = field(node, "body") {
                walk.statement(body);
            }
        });
    }

    /// Visit a `try` with everything that belongs to it. Each resource is closed at its end.
    ///
    /// Args:
    /// - `node`: `try_statement` or `try_with_resources_statement`.
    fn try_statement(&mut self, node: Node<'t>) {
        self.block("try", |walk| {
            for resource in field(node, "resources").into_iter().flat_map(named) {
                let value = if let Some(name) = field(resource, "name") {
                    let ty = field(resource, "type").map_or_else(|| "?".into(), |ty| walk.ty(ty));
                    let value = field(resource, "value");
                    let given = value.map_or_else(
                        || "?".into(),
                        |value| {
                            walk.visit(value);
                            walk.value(value)
                        },
                    );
                    walk.variable(name, &ty, &given);
                    walk.text(name).to_owned()
                } else {
                    walk.children(resource);
                    let value = named(resource).last();
                    value.map_or_else(|| "?".into(), |value| walk.value(value))
                };
                let call = join(&value, "close");
                walk.site(resource, SiteKind::Implicit, &call, vec![]);
            }
            if let Some(body) = field(node, "body") {
                walk.children(body);
            }
        });
        for part in named(node).filter(|part| part.kind().ends_with("_clause")) {
            self.visit(part);
        }
    }

    /// Visit a `catch` with its variable, which has one of the listed types.
    ///
    /// Args:
    /// - `node`: `catch_clause`.
    fn catch_clause(&mut self, node: Node<'t>) {
        self.block("catch", |walk| {
            for parameter in of_kind(node, "catch_formal_parameter") {
                let types = of_kind(parameter, "catch_type").flat_map(named);
                let types: Vec<String> = types.map(|ty| walk.ty(ty)).collect();
                if let Some(name) = field(parameter, "name") {
                    walk.variable(name, &types.join("|"), "?");
                }
            }
            if let Some(body) = field(node, "body") {
                walk.children(body);
            }
        });
    }

    /// Visit a `switch`. Each case with `->` gets a scope of its own, and the cases of the older
    /// form share one. A bare name in a label is a constant of the type that is switched on.
    ///
    /// Args:
    /// - `node`: `switch_expression`.
    fn switch(&mut self, node: Node<'t>) {
        self.part(node, "condition");
        let subject = field(node, "condition").map_or_else(|| "?".into(), |c| self.value(c));
        let cases = field(node, "body").into_iter().flat_map(named);
        // In the older form all cases share their variables.
        self.block("switch", |walk| {
            for case in cases {
                if case.kind() == "switch_rule" {
                    walk.block("case", |walk| walk.case(case, &subject));
                } else {
                    walk.case(case, &subject);
                }
            }
        });
    }

    /// Visit one case of a `switch` in the current scope.
    ///
    /// Args:
    /// - `node`: `switch_rule` or `switch_block_statement_group`.
    /// - `subject`: Normalized expression that is switched on.
    fn case(&mut self, node: Node<'t>, subject: &str) {
        for part in named(node) {
            if part.kind() != "switch_label" {
                self.statement(part);
                continue;
            }
            for label in named(part) {
                match label.kind() {
                    "identifier" => {
                        let constant = join(subject, self.text(label));
                        self.site(label, SiteKind::Read, &constant, vec![]);
                    }
                    "pattern" => self.pattern(label),
                    _ => self.visit(label),
                }
            }
        }
    }

    /// Declare the variables of a pattern, and record the classes it checks for.
    ///
    /// Args:
    /// - `node`: `pattern`, `type_pattern`, `record_pattern` or a part of one.
    fn pattern(&mut self, node: Node<'t>) {
        match node.kind() {
            "type_pattern" | "record_pattern_component" => {
                let parts: Vec<Node<'t>> = named(node).collect();
                if let [.., ty, name] = parts.as_slice() {
                    self.class_use(*ty);
                    self.variable(*name, &self.ty(*ty), "?");
                }
            }
            "record_pattern" => {
                for part in named(node) {
                    if part.kind() == "record_pattern_body" {
                        self.pattern(part);
                    } else {
                        self.class_use(part);
                    }
                }
            }
            _ => {
                for part in named(node) {
                    self.pattern(part);
                }
            }
        }
    }

    // ---- expressions ----

    /// Visit a value that a declared type receives. A lambda learns its parameters from it.
    ///
    /// Args:
    /// - `node`: The expression.
    /// - `expected`: Declared type, empty without one.
    fn value_given(&mut self, node: Node<'t>, expected: &str) {
        match node.kind() {
            "lambda_expression" => self.lambda(node, "lambda", "", vec![], expected),
            "parenthesized_expression" => {
                for inner in named(node) {
                    self.value_given(inner, expected);
                }
            }
            "ternary_expression" => {
                self.part(node, "condition");
                for branch in ["consequence", "alternative"] {
                    if let Some(branch) = field(node, branch) {
                        self.value_given(branch, expected);
                    }
                }
            }
            _ => self.visit(node),
        }
    }

    /// Visit a lambda and record where it is used.
    ///
    /// Args:
    /// - `node`: `lambda_expression`.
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
        let (Some(list), Some(body)) = (field(node, "parameters"), field(node, "body")) else {
            return;
        };
        let untyped = |name: Node<'t>| (self.text(name).to_owned(), "var".to_owned());
        let parameters: Vec<(String, String)> = match list.kind() {
            "identifier" => vec![untyped(list)],
            "inferred_parameters" => named(list).map(untyped).collect(),
            _ => {
                let typed = self.parameters(Some(list)).into_iter();
                typed.map(|p| (p.name, p.ty)).collect()
            }
        };
        let own = self.f.scope_name(scope).to_owned();
        self.literals.insert(node.id(), own.clone());
        let literal = FunctionLiteral {
            callee: callee.into(),
            args,
            expected: expected.into(),
            parameters: parameters.len(),
            result: "?".into(),
        };
        self.scoping.literals.insert(own.clone(), literal);
        let before = std::mem::take(&mut self.returns);
        self.within(scope, self.owner, |walk| {
            for (i, (name, ty)) in parameters.into_iter().enumerate() {
                let ty = if ty == "var" {
                    format!("={own}\0#{i}")
                } else {
                    ty
                };
                walk.f.bind(walk.name(&name), ty);
            }
            let result = if body.kind() == "block" {
                walk.children(body);
                let mut values = vec![];
                walk.returned_values(body, &mut values);
                match values.as_slice() {
                    [] => "as[void]".into(),
                    [only] => only.clone(),
                    _ => format!("when[{}]", values.join(",")),
                }
            } else {
                walk.visit(body);
                walk.value(body)
            };
            walk.scoping.literals.get_mut(&own).unwrap().result = result;
        });
        self.returns = before;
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
                "lambda_expression" | "class_body" | "class_declaration" => {}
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

    /// Visit the value that a member is reached through.
    ///
    /// Args:
    /// - `node`: `method_invocation` or `field_access`.
    fn receiver(&mut self, node: Node<'t>) {
        let Some(object) = field(node, "object") else {
            return;
        };
        // `super.save()` and `Base.super.save()` have no value before the dot.
        let is_super = named(node).any(|part| part.kind() == "super");
        if object.kind() == "identifier" && !is_super {
            self.site(object, SiteKind::Receiver, self.text(object), vec![]);
        } else if !is_super {
            self.visit(object);
        }
    }

    /// Record a call and visit its receiver and arguments.
    ///
    /// Args:
    /// - `node`: `method_invocation`.
    fn call(&mut self, node: Node<'t>) {
        let Some(name) = field(node, "name") else {
            return self.children(node);
        };
        // The receiver comes first, because its value names the lambdas inside it.
        self.receiver(node);
        let expr = join(&self.object(node), self.text(name));
        let list = field(node, "arguments");
        self.site(node, SiteKind::Call, &expr, self.arguments(list));
        self.given_arguments(list, &expr);
    }

    /// Visit the arguments of a call.
    ///
    /// Args:
    /// - `list`: `argument_list`, if the call has one.
    /// - `callee`: Normalized callee, empty if it is not known.
    fn given_arguments(&mut self, list: Option<Node<'t>>, callee: &str) {
        let args = self.arguments(list);
        let label = callee.rsplit('.').next().unwrap_or(callee).to_owned();
        for argument in list.into_iter().flat_map(named) {
            if argument.kind() == "lambda_expression" && !callee.is_empty() {
                self.lambda(argument, &label, callee, args.clone(), "");
            } else {
                self.visit(argument);
            }
        }
    }

    /// Record `new Store(1)`, also with a class body after it, which is a class of its own.
    ///
    /// Args:
    /// - `node`: `object_creation_expression`.
    fn creation(&mut self, node: Node<'t>) {
        let Some(ty) = field(node, "type") else {
            return self.children(node);
        };
        let ty = self.ty(ty);
        // `outer.new Inner()`
        let outer = named(node).next().filter(|first| {
            first.id() != field(node, "type").map_or(0, |ty| ty.id())
                && !first.kind().ends_with("annotation")
                && first.kind() != "type_arguments"
        });
        let mut class = class_name(&ty).to_owned();
        if let Some(outer) = outer {
            self.visit(outer);
            class = join(&self.value(outer), &class);
        }
        let list = field(node, "arguments");
        self.site(node, SiteKind::Call, &class, self.arguments(list));
        self.given_arguments(list, &class);
        if let Some(body) = of_kind(node, "class_body").next() {
            let bare = class.rsplit('.').next().unwrap_or(&class);
            let name = self.name(&format!("new-{bare}"));
            let index = self.declare(node, name, "class", Some(body));
            self.f.units[index].bases = vec![ty];
            let full = &self.f.units[index].name;
            let local = full.rsplit('.').next().unwrap_or(full).to_owned();
            self.classes.insert(node.id(), local);
            self.class_body(body, index, None);
        }
    }

    /// Record `Store::save`, `store::save` or `Store::new`.
    ///
    /// Args:
    /// - `node`: `method_reference`.
    fn method_reference(&mut self, node: Node<'t>) {
        let mut cursor = node.walk();
        let parts: Vec<Node<'t>> = node.children(&mut cursor).collect();
        let (Some(&left), Some(&name)) = (parts.first(), parts.last()) else {
            return;
        };
        let is_type = left.kind().ends_with("_type") || left.kind().ends_with("type_identifier");
        let receiver = if is_type {
            class_name(&self.ty(left)).to_owned()
        } else {
            self.value(left)
        };
        if name.kind() == "new" {
            self.site(node, SiteKind::Reference, &receiver, vec![]);
            return;
        }
        if left.kind() == "identifier" {
            self.site(left, SiteKind::Receiver, &receiver, vec![]);
        } else if !is_type {
            self.visit(left);
        }
        let expr = join(&receiver, self.text(name));
        self.site(node, SiteKind::Reference, &expr, vec![]);
    }

    /// Record a class that the code checks a value for, or takes as a value.
    ///
    /// Args:
    /// - `node`: Its type.
    fn class_use(&mut self, node: Node<'t>) {
        let ty = if node.kind() == "identifier" {
            self.text(node).to_owned()
        } else {
            self.ty(node)
        };
        if ty != "var" {
            self.site(node, SiteKind::Reference, class_name(&ty), vec![]);
        }
    }

    /// Visit `value instanceof Type name`. The variable is visible in the code after it.
    ///
    /// Args:
    /// - `node`: `instanceof_expression`.
    fn type_check(&mut self, node: Node<'t>) {
        self.part(node, "left");
        if let Some(pattern) = field(node, "pattern") {
            self.pattern(pattern);
        }
        if let Some(ty) = field(node, "right") {
            self.class_use(ty);
            if let Some(name) = field(node, "name") {
                self.variable(name, &self.ty(ty), "?");
            }
        }
    }

    /// Record what an assignment writes, and visit what is evaluated for it.
    ///
    /// Args:
    /// - `node`: `assignment_expression`.
    fn assignment(&mut self, node: Node<'t>) {
        if let Some(target) = field(node, "left") {
            match target.kind() {
                "identifier" => {
                    self.site(target, SiteKind::Write, self.text(target), vec![]);
                }
                "field_access" => {
                    self.receiver(target);
                    let expr = self.value(target);
                    self.site(target, SiteKind::Write, &expr, vec![]);
                }
                _ => self.visit(target),
            }
        }
        self.part(node, "right");
    }

    /// Record a string that may be a qualified name.
    ///
    /// Args:
    /// - `node`: `string_literal`.
    fn string(&mut self, node: Node<'t>) {
        let text = self.text(node).trim_matches('"');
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
        self.children(node);
    }
}

/// Name the language-wide contract of a method that library code and the language call.
///
/// Its callers are mostly places that do not name it: a hash table, a string, a loop.
///
/// Args:
/// - `name`: Method name.
/// - `parameters`: Its parameters.
/// - `overrides`: True if it has the annotation `@Override`.
///
/// Returns:
/// The convention's ID, or `None` for a method whose callers have to be looked at.
fn convention(name: &str, parameters: &[Parameter<'_>], overrides: bool) -> Option<String> {
    let types: Vec<&str> = parameters.iter().map(|p| p.ty.as_str()).collect();
    let known = match (name, types.as_slice()) {
        ("equals", ["java.lang.Object"]) | ("hashCode" | "toString", []) => true,
        ("compareTo", [_]) | ("iterator" | "hasNext" | "next", []) => overrides,
        _ => false,
    };
    known.then(|| format!("convention.{name}"))
}
