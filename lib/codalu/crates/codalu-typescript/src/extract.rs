//! Extract JavaScript and TypeScript syntax and lexical references from Oxc.
//! The view resolves paths later, including imports from unsaved files.
use codalu_core::{Facts, Scope, Unit, join};
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_semantic::{Scoping, SemanticBuilder};
use oxc_span::{GetSpan, SourceType, Span};
use oxc_syntax::{operator::BinaryOperator, scope::ScopeFlags};
use std::path::Path;

/// Collect facts for one module. On syntax errors keep current text hits only.
pub fn extract(text: &str, path: &Path) -> Facts {
    let Ok(mut mode) = SourceType::from_path(path) else {
        return Facts::broken(text, "unsupported dialect".into());
    };
    if mode.is_javascript() {
        mode = mode.with_jsx(true);
    }
    let arena = oxc_allocator::Allocator::default();
    let parsed = oxc_parser::Parser::new(&arena, text, mode).parse();
    if parsed.fatal_error || parsed.diagnostics.errors().next().is_some() {
        return Facts::broken(text, "JavaScript or TypeScript syntax error".into());
    }
    let mut f = Facts::new(text);
    f.exports.extend(
        parsed
            .module_record
            .exported_bindings
            .keys()
            .map(|n| n.as_str().to_owned()),
    );
    let analysis = SemanticBuilder::new_compiler().build(&parsed.program);
    let mut v = Collector {
        text,
        f,
        owner: 0,
        scope: Scope::Unit(0),
        scoping: analysis.semantic.scoping(),
        access: None,
    };
    v.visit_program(&parsed.program);
    v.f.finish(text)
}

struct Collector<'s> {
    text: &'s str,
    f: Facts,
    owner: usize,
    scope: Scope,
    scoping: &'s Scoping,
    access: Option<(Span, &'static str)>,
}
impl<'s> Collector<'s> {
    fn src(&self, s: Span) -> &'s str {
        &self.text[s.start as usize..s.end as usize]
    }
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    fn site(&mut self, s: Span, kind: &'static str, expr: &str, args: Vec<String>) {
        self.f.site(self.owner, s.start, s.end, kind, expr, args);
        self.f.sites.last_mut().unwrap().scope = self.scope;
    }

    /// Preserve the module specifier separately from a named export. In
    /// particular, a dot in './store.js' is not a namespace separator.
    fn link(&mut self, source: &str, name: &str) -> String {
        let key = join(source, name);
        self.f
            .specifiers
            .insert(key.clone(), (source.to_owned(), name.to_owned()));
        key
    }

    fn documentation(&self, at: u32) -> &'s str {
        let mut text = self.text[..at as usize].trim_end();
        for prefix in ["declare", "default", "export"] {
            text = text.trim_end_matches(prefix).trim_end();
        }
        if !text.ends_with("*/") {
            return "";
        }
        text.rfind("/**")
            .map(|i| &text[i..])
            .filter(|doc| doc.matches("*/").count() == 1)
            .unwrap_or("")
    }

    fn define(
        &mut self,
        span: Span,
        name: &str,
        kind: &'static str,
        end: u32,
        bases: Vec<String>,
        overload: bool,
    ) -> usize {
        let convention = matches!(
            name,
            "[Symbol::iterator]" | "[Symbol::asyncIterator]" | "[Symbol::toPrimitive]"
        )
        .then(|| format!("convention.{}", name.replace("::", ".")));
        // Include attached documentation in the child's span, so editing
        // the promise on one method doesn't also invalidate the whole class.
        let doc = self.documentation(span.start);
        let start = if doc.is_empty() {
            span.start
        } else {
            self.text[..span.start as usize]
                .rfind(doc)
                .map_or(span.start, |i| i as u32)
        };
        self.f.define(
            Unit {
                name: self.name(name),
                kind,
                convention,
                start,
                end: span.end,
                signature: self.text[span.start as usize..end as usize].trim().into(),
                doc: doc.into(),
                bases,
                overload,
                ..Default::default()
            },
            self.text,
        )
    }

    /// Enter a named declaration or an anonymous expression scope. Only
    /// named functions and methods become independent review units.
    fn enter(&mut self, id: Option<usize>, offset: u32) -> (usize, Scope) {
        let previous = (self.owner, self.scope);
        if let Some(i) = id {
            self.scope = Scope::Unit(i as u32);
            if self.f.units[i].kind != "class" {
                self.owner = i;
            }
        } else {
            self.scope = self.f.local_scope(&self.name(""), offset);
        }
        previous
    }

    fn bounds(&mut self, params: Option<&TSTypeParameterDeclaration>) {
        for p in params.into_iter().flat_map(|x| &x.params) {
            self.f.type_bounds.insert(
                self.name(p.name.name.as_str()),
                p.constraint
                    .as_ref()
                    .map_or("?", |t| self.src(t.span()))
                    .to_owned(),
            );
        }
    }

    /// Parameter properties in a TS constructor also declare instance fields.
    fn signature(
        &mut self,
        params: &FormalParameters,
        returns: Option<&TSTypeAnnotation>,
        id: Option<usize>,
        class: &str,
    ) {
        for param in &params.items {
            let name = self.src(param.pattern.span());
            let ty = param
                .type_annotation
                .as_ref()
                .map_or("?", |a| self.src(a.type_annotation.span()));
            self.f.bind(self.name(name), ty.into());
            if let Some(i) = id {
                self.f.units[i].params.push((name.into(), ty.into()));
                if (param.accessibility.is_some() || param.readonly) && !class.is_empty() {
                    self.f.bind(join(class, name), ty.into());
                }
            }
        }
        if let (Some(i), Some(ret)) = (id, returns) {
            self.f.units[i].returns = self.src(ret.type_annotation.span()).into();
        }
    }

    fn function<'a>(
        &mut self,
        x: &Function<'a>,
        span: Span,
        name: Option<&str>,
        kind: &'static str,
    ) {
        let class = self.name("");
        let id = name.map(|n| {
            self.define(
                span,
                n,
                kind,
                x.body.as_ref().map_or(span.end, |b| b.span.start),
                vec![],
                x.body.is_none(),
            )
        });
        let before = self.enter(id, span.start);
        if matches!(kind, "method" | "get" | "set") {
            self.f.bind(self.name("this"), class.clone());
        }
        self.bounds(x.type_parameters.as_deref());
        self.signature(&x.params, x.return_type.as_deref(), id, &class);
        self.visit_formal_parameters(&x.params);
        if let Some(body) = &x.body {
            self.visit_function_body(body);
        }
        (self.owner, self.scope) = before;
    }

    fn arrow(&mut self, x: &ArrowFunctionExpression, span: Span, name: Option<&str>) {
        let id = name.map(|n| self.define(span, n, "function", x.body.span().start, vec![], false));
        let before = self.enter(id, span.start);
        self.bounds(x.type_parameters.as_deref());
        self.signature(&x.params, x.return_type.as_deref(), id, "");
        self.visit_formal_parameters(&x.params);
        if let Some(i) = id
            && !matches!(x.body, ArrowFunctionBody::FunctionBody(_))
        {
            self.returned(x.body.span(), i);
        }
        self.visit_arrow_function_body(&x.body);
        (self.owner, self.scope) = before;
    }

    fn returned(&mut self, span: Span, i: usize) {
        let ty = self.f.units[i].returns.clone();
        if !ty.is_empty() {
            self.site(span, "return", self.src(span), vec![ty]);
        }
    }

    fn property_name(&self, key: &PropertyKey) -> String {
        let name = self.src(key.span()).trim_matches(['"', '\'']);
        match name {
            "Symbol.iterator" | "Symbol.asyncIterator" | "Symbol.toPrimitive" => {
                format!("[{}]", name.replace('.', "::"))
            }
            _ => name.to_string(),
        }
    }

    /// A literal index is another spelling of a member. A computed index
    /// without a known name is a dynamic lookup.
    fn callee(&self, expr: &Expression) -> String {
        match expr {
            Expression::ComputedMemberExpression(x)
                if matches!(x.expression, Expression::StringLiteral(_)) =>
            {
                join(
                    self.src(x.object.span()),
                    self.src(x.expression.span()).trim_matches(['"', '\'']),
                )
            }
            _ => self.src(expr.span()).replace("?.", "."),
        }
    }

    /// Walk the receiver of a member call. Walking the entire callee again
    /// would duplicate its call site, while skipping it loses f() in f().g().
    fn receiver(&mut self, expr: &Expression) {
        match expr {
            Expression::StaticMemberExpression(x) => self.visit_expression(&x.object),
            Expression::ComputedMemberExpression(x) => {
                self.visit_expression(&x.object);
                self.visit_expression(&x.expression);
            }
            Expression::Identifier(_) | Expression::Super(_) => {}
            _ => self.visit_expression(expr),
        }
    }

    fn member(&mut self, span: Span, expr: &str) {
        let kind = self
            .access
            .filter(|(target, _)| *target == span)
            .map_or("read", |(_, kind)| kind);
        if kind == "update" {
            self.site(span, "read", expr, vec![]);
            self.site(span, "write", expr, vec![]);
        } else {
            self.site(span, kind, expr, vec![]);
        }
    }
}

impl<'a> Visit<'a> for Collector<'_> {
    fn visit_import_declaration(&mut self, x: &ImportDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        let runtime = x.import_kind != ImportOrExportKind::Type;
        if runtime && x.specifiers.as_ref().is_none_or(|s| s.is_empty()) {
            let link = self.link(source, "");
            self.site(x.span, "import", &link, vec![]);
        }
        for sp in x.specifiers.iter().flatten() {
            let (local, name, is_value) = match sp {
                ImportDeclarationSpecifier::ImportSpecifier(i) => (
                    i.local.name.as_str(),
                    self.src(i.imported.span()),
                    i.import_kind != ImportOrExportKind::Type,
                ),
                ImportDeclarationSpecifier::ImportNamespaceSpecifier(i) => {
                    (i.local.name.as_str(), "", true)
                }
                ImportDeclarationSpecifier::ImportDefaultSpecifier(i) => {
                    (i.local.name.as_str(), "default", true)
                }
            };
            let link = self.link(source, name);
            self.f.alias(self.name(local), link.clone());
            if runtime && is_value {
                let kind = if !name.is_empty() && name != "default" && name != local {
                    "alias"
                } else {
                    "import"
                };
                self.site(sp.span(), kind, &link, vec![]);
            }
        }
    }

    fn visit_export_from_declaration(&mut self, x: &ExportFromDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        for sp in &x.specifiers {
            let name = self.src(sp.local.span());
            let exported = self.src(sp.exported.span());
            let dest = self.link(source, name);
            self.f.alias(self.name(exported), dest.clone());
            self.f.exports.insert(exported.into());
            if x.export_kind != ImportOrExportKind::Type
                && sp.export_kind != ImportOrExportKind::Type
            {
                self.site(
                    sp.span,
                    if name == exported { "import" } else { "alias" },
                    &dest,
                    vec![],
                );
            }
        }
    }
    fn visit_export_named_declaration(&mut self, x: &ExportNamedDeclaration<'a>) {
        for sp in &x.specifiers {
            let name = self.src(sp.local.span());
            let exported = self.src(sp.exported.span());
            self.f.exports.insert(exported.into());
            if exported != name {
                self.f
                    .value_aliases
                    .insert(self.name(exported), name.into());
            }
            if x.export_kind != ImportOrExportKind::Type
                && sp.export_kind != ImportOrExportKind::Type
            {
                self.site(sp.span, "reference", name, vec![]);
            }
        }
    }
    fn visit_export_all_declaration(&mut self, x: &ExportAllDeclaration<'a>) {
        let from = self.link(x.source.value.as_str().unwrap_or(""), "");
        if let Some(exported) = &x.exported {
            let name = self.src(exported.span());
            self.f.alias(self.name(name), from.clone());
            self.f.exports.insert(name.into());
        } else {
            self.f.export_all.push(from.clone());
        }
        if x.export_kind != ImportOrExportKind::Type {
            self.site(x.span, "import", &from, vec![]);
        }
    }
    fn visit_export_default_declaration(&mut self, x: &ExportDefaultDeclaration<'a>) {
        let name = match &x.declaration {
            ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                f.id.as_ref().map(|i| i.name.as_str())
            }
            ExportDefaultDeclarationKind::ClassDeclaration(c) => {
                c.id.as_ref().map(|i| i.name.as_str())
            }
            ExportDefaultDeclarationKind::Identifier(i) => Some(i.name.as_str()),
            _ => None,
        };
        if let Some(name) = name {
            self.f
                .value_aliases
                .insert(self.name("default"), name.into());
        }
        if let ExportDefaultDeclarationKind::FunctionDeclaration(f) = &x.declaration
            && f.id.is_none()
        {
            self.function(f, f.span, Some("default"), "function");
        } else {
            walk::walk_export_default_declaration(self, x);
        }
    }

    fn visit_class(&mut self, x: &Class<'a>) {
        let Some(id) = &x.id else {
            walk::walk_class(self, x);
            return;
        };
        let mut bases: Vec<_> = x
            .heritage
            .iter()
            .map(|e| self.src(e.expression.span()).into())
            .collect();
        bases.extend(
            x.implements
                .iter()
                .map(|e| self.src(e.expression.span()).to_string()),
        );
        let mut span = x.span;
        if let Some(dec) = x.decorators.first() {
            span.start = span.start.min(dec.span.start);
        }
        let idx = self.define(
            span,
            id.name.as_str(),
            "class",
            x.body.span.start,
            bases,
            false,
        );
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(base) = &x.heritage {
            self.visit_expression(&base.expression);
        }
        let before = self.enter(Some(idx), x.span.start);
        self.bounds(x.type_parameters.as_deref());
        self.visit_class_body(&x.body);
        (self.owner, self.scope) = before;
    }
    fn visit_ts_interface_declaration(&mut self, x: &TSInterfaceDeclaration<'a>) {
        let mut bases: Vec<_> = x
            .extends
            .iter()
            .map(|b| self.src(b.type_name.span()).to_owned())
            .collect();
        bases.push("Protocol".into());
        let idx = self.define(
            x.span,
            x.id.name.as_str(),
            "class",
            x.body.span.start,
            bases,
            false,
        );
        let before = self.enter(Some(idx), x.span.start);
        self.bounds(x.type_parameters.as_deref());
        self.visit_ts_interface_body(&x.body);
        (self.owner, self.scope) = before;
    }
    fn visit_ts_index_signature(&mut self, _: &TSIndexSignature<'a>) {
        self.f.dynamic.insert(self.name(""));
    }
    fn visit_ts_method_signature(&mut self, x: &TSMethodSignature<'a>) {
        let id = self.define(
            x.span,
            &self.property_name(&x.key),
            "method",
            x.span.end,
            vec![],
            false,
        );
        let before = self.enter(Some(id), x.span.start);
        self.signature(&x.params, x.return_type.as_deref(), Some(id), "");
        (self.owner, self.scope) = before;
    }
    fn visit_method_definition(&mut self, x: &MethodDefinition<'a>) {
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        let kind = match x.kind {
            MethodDefinitionKind::Get => "get",
            MethodDefinitionKind::Set => "set",
            _ => "method",
        };
        self.function(&x.value, x.span, Some(&self.property_name(&x.key)), kind);
    }
    fn visit_property_definition(&mut self, x: &PropertyDefinition<'a>) {
        let key = self.name(&self.property_name(&x.key));
        if let Some(ty) = &x.type_annotation {
            let ty = self.src(ty.type_annotation.span());
            self.f.bind(key, ty.into());
            if let Some(init) = &x.value {
                self.site(x.span, "assign", self.src(init.span()), vec![ty.into()]);
            }
        } else if let Some(init) = &x.value {
            self.f.bind(key, format!("={}", self.src(init.span())));
        }
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(v) = &x.value {
            self.visit_expression(v);
        }
    }

    fn visit_decorator(&mut self, x: &Decorator<'a>) {
        if matches!(x.expression, Expression::CallExpression(_)) {
            self.visit_expression(&x.expression);
        } else {
            self.site(x.span, "decorate", self.src(x.expression.span()), vec![]);
        }
    }
    fn visit_function(&mut self, x: &Function<'a>, _: ScopeFlags) {
        self.function(
            x,
            x.span,
            x.id.as_ref().map(|i| i.name.as_str()),
            "function",
        );
    }
    fn visit_arrow_function_expression(&mut self, x: &ArrowFunctionExpression<'a>) {
        self.arrow(x, x.span, None);
    }
    fn visit_variable_declarator(&mut self, x: &VariableDeclarator<'a>) {
        let name = self.src(x.id.span());
        let key = self.name(name);
        if let Some(a) = &x.type_annotation {
            let ty = self.src(a.type_annotation.span());
            self.f.bind(key.clone(), ty.into());
            if let Some(expr) = &x.init {
                self.site(x.span, "assign", self.src(expr.span()), vec![ty.into()]);
                self.f.claims.insert(key.clone(), a.span.start);
            }
        }
        if let Some(expr) = &x.init {
            let raw = self.src(expr.span());
            match expr {
                Expression::ArrowFunctionExpression(a) => {
                    self.arrow(a, x.span, Some(name));
                    return;
                }
                Expression::FunctionExpression(f) => {
                    self.function(f, x.span, Some(name), "function");
                    return;
                }
                Expression::Identifier(_) | Expression::StaticMemberExpression(_)
                    if self.owner == 0 =>
                {
                    self.f.value_aliases.insert(key.clone(), raw.into());
                }
                _ => {}
            }
            if x.type_annotation.is_none() || matches!(expr, Expression::NewExpression(_)) {
                self.f.bind(key, format!("={raw}"));
            }
            self.visit_expression(expr);
        }
    }
    fn visit_return_statement(&mut self, x: &ReturnStatement<'a>) {
        if let Some(a) = &x.argument
            && matches!(self.scope, Scope::Unit(_))
        {
            self.returned(a.span(), self.owner);
        }
        walk::walk_return_statement(self, x);
    }
    fn visit_for_of_statement(&mut self, x: &ForOfStatement<'a>) {
        self.visit_expression(&x.right);
        let previous = self.enter(None, x.span.start);
        if let ForStatementLeft::VariableDeclaration(decl) = &x.left {
            for d in &decl.declarations {
                self.f.bind(
                    self.name(self.src(d.id.span())),
                    format!("={}#0", self.src(x.right.span())),
                );
            }
        }
        self.visit_statement(&x.body);
        (self.owner, self.scope) = previous;
    }

    fn visit_call_expression(&mut self, x: &CallExpression<'a>) {
        self.site(
            x.span,
            "call",
            &self.callee(&x.callee),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.receiver(&x.callee);
        for arg in &x.arguments {
            self.visit_argument(arg);
        }
    }
    fn visit_new_expression(&mut self, x: &NewExpression<'a>) {
        self.site(
            x.span,
            "call",
            &self.callee(&x.callee),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.receiver(&x.callee);
        for arg in &x.arguments {
            self.visit_argument(arg);
        }
    }
    fn visit_binary_expression(&mut self, x: &BinaryExpression<'a>) {
        if x.operator == BinaryOperator::Instanceof {
            self.f.guard(
                self.owner,
                self.src(x.left.span()),
                self.src(x.right.span()),
            );
        }
        walk::walk_binary_expression(self, x);
    }
    fn visit_ts_as_expression(&mut self, x: &TSAsExpression<'a>) {
        let key = self.name(self.src(x.span));
        self.f
            .bind(key.clone(), self.src(x.type_annotation.span()).into());
        self.f.claims.insert(key, x.span.start);
        self.visit_expression(&x.expression);
    }
    fn visit_assignment_expression(&mut self, x: &AssignmentExpression<'a>) {
        let dest = self.src(x.left.span());
        let src = self.src(x.right.span());
        let key = if let Some(field) = dest.strip_prefix("this.") {
            let owner = &self.f.units[self.owner].name;
            join(owner.rsplit_once('.').map_or("", |p| p.0), field)
        } else {
            self.name(dest)
        };
        if dest.contains('.') || self.f.types.contains_key(&key) {
            self.site(x.span, "store", src, vec![dest.into()]);
        }
        self.f.bind(key, format!("={}\0{src}", self.name("")));
        let old = self.access.replace((
            x.left.span(),
            if x.operator.is_assign() {
                "write"
            } else {
                "update"
            },
        ));
        self.visit_assignment_target(&x.left);
        self.access = old;
        self.visit_expression(&x.right);
    }
    fn visit_update_expression(&mut self, x: &UpdateExpression<'a>) {
        let old = self.access.replace((x.argument.span(), "update"));
        walk::walk_update_expression(self, x);
        self.access = old;
    }
    fn visit_unary_expression(&mut self, x: &UnaryExpression<'a>) {
        if x.operator.as_str() == "delete" {
            let old = self.access.replace((x.argument.span(), "delete"));
            self.visit_expression(&x.argument);
            self.access = old;
        } else {
            walk::walk_unary_expression(self, x);
        }
    }
    fn visit_static_member_expression(&mut self, x: &StaticMemberExpression<'a>) {
        self.member(x.span, &self.src(x.span).replace("?.", "."));
        self.visit_expression(&x.object);
    }
    fn visit_computed_member_expression(&mut self, x: &ComputedMemberExpression<'a>) {
        if let Expression::StringLiteral(name) = &x.expression {
            self.member(
                x.span,
                &join(self.src(x.object.span()), name.value.as_str().unwrap_or("")),
            );
        } else {
            self.f
                .lint
                .push((x.span.start, "computed member name".into()));
        }
        walk::walk_computed_member_expression(self, x);
    }
    fn visit_identifier_reference(&mut self, x: &IdentifierReference<'a>) {
        if let Some(id) = x.reference_id.get() {
            let reference = self.scoping.get_reference(id);
            if reference.is_type() || !reference.is_read() {
                return;
            }
        }
        self.site(x.span, "reference", x.name.as_str(), vec![]);
    }
    fn visit_jsx_opening_element(&mut self, x: &JSXOpeningElement<'a>) {
        let tag = self.src(x.name.span());
        if tag.contains('.') || tag.starts_with(char::is_uppercase) {
            self.site(x.name.span(), "reference", tag, vec![]);
        }
        for a in &x.attributes {
            self.visit_jsx_attribute_item(a);
        }
    }
    fn visit_jsx_closing_element(&mut self, _: &JSXClosingElement<'a>) {}
    fn visit_ts_type(&mut self, _: &TSType<'a>) {}
    fn visit_string_literal(&mut self, x: &StringLiteral<'a>) {
        if let Some(s) = x.value.as_str()
            && s.contains('.')
            && !s.contains(char::is_whitespace)
        {
            self.site(x.span, "name_in_text", &s.replace(':', "."), vec![]);
        }
    }
}
