//! Extract review units, lexical bindings and uses from JavaScript and TypeScript.
//!
//! An arrow assigned to `const save` can be reviewed under that name. An
//! inline arrow passed to `forEach` instead contributes uses to its enclosing
//! unit, while retaining its own parameters. That distinction lets an edit
//! select the enclosing caller without resolving a parameter in the wrong scope.
//!
//! Module specifiers are linked only after the worker knows which files exist.
//! All positions here refer to the same decoded source buffer.

use codalu_core::{CallShape, Facts, LintKind, Scope, SiteKind, Unit, join};
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_semantic::{Scoping, SemanticBuilder};
use oxc_span::{GetSpan, SourceType, Span};
use oxc_syntax::{operator::BinaryOperator, scope::ScopeFlags};
use std::path::Path;

/// Separate syntax that belongs to the file from import destinations that
/// may change across snapshots. Use lexical information to distinguish
/// value references from type-only uses.
///
/// Args:
/// - `text`: Decoded UTF-8 buffer small enough for `u32` byte positions.
/// - `path`: Filename selecting the grammar, never opened here.
///
/// Returns:
/// Unlinked file facts, or current word hits and a gap on unsupported or broken syntax.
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
        typed: mode.is_typescript(),
        access: None,
    };
    v.visit_program(&parsed.program);
    v.f.finish(text)
}

/// How a surrounding expression uses its exact property target.
/// Compound updates can trigger both accessors on the same object.
#[derive(Clone, Copy)]
enum Mutation {
    Assign,
    Update,
    Delete,
}

/// Walk one parsed file with separate review and lookup scopes. Use Oxc's
/// reference information to suppress type-only uses. A temporary access
/// mode applies to the exact target of an assignment, update or deletion.
struct Collector<'s> {
    text: &'s str,
    f: Facts,
    owner: usize,
    scope: Scope,
    scoping: &'s Scoping,
    typed: bool,
    access: Option<(Span, Mutation)>,
}
impl<'s> Collector<'s> {
    /// Recover exact syntax without guessing where a repeated name came from.
    ///
    /// Args:
    /// - `s`: Span from the current source buffer. Invalid byte boundaries panic.
    ///
    /// Returns:
    /// Original UTF-8 slice covered by that span.
    fn src(&self, s: Span) -> &'s str {
        &self.text[s.start as usize..s.end as usize]
    }
    /// Identify a binding relative to the current file.
    ///
    /// Args:
    /// - `n`: Local name, empty for the scope itself.
    ///
    /// Returns:
    /// Name qualified by the current lexical parents.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    /// Associate an operation with the responsible review unit and the scope
    /// that determines the meaning of its names.
    ///
    /// Args:
    /// - `s`: Byte range of the supporting syntax.
    /// - `kind`: Operation being indexed.
    /// - `expr`: Lookup expression after syntax normalization.
    /// - `args`: Arguments or type evidence for this operation.
    fn site(&mut self, s: Span, kind: SiteKind, expr: &str, args: Vec<String>) {
        self.f.site(self.owner, s.start, s.end, kind, expr, args);
        self.f.sites.last_mut().unwrap().scope = self.scope;
    }

    /// Defer import resolution so the same syntax can be reused across edits.
    /// Retain the module and export separately in the file's specifier table.
    ///
    /// Args:
    /// - `source`: Written module specifier.
    /// - `name`: Export name, `default` for a default import or empty for the module.
    ///
    /// Returns:
    /// The key other facts use to refer to this import.
    fn link(&mut self, source: &str, name: &str) -> String {
        let key = join(source, name);
        self.f
            .specifiers
            .insert(key.clone(), (source.to_owned(), name.to_owned()));
        key
    }

    /// Associate an adjacent JSDoc block with a declaration, allowing common
    /// `export`, `default` and `declare` modifiers between them.
    ///
    /// Args:
    /// - `at`: Start byte of the declaration. Must be a character boundary in the buffer.
    ///
    /// Returns:
    /// The comment including delimiters, or empty text when no single block matches.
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

    /// Create a review unit whose own text includes its attached JSDoc. Preserve
    /// recognized well-known symbol contracts and consecutive overloads.
    ///
    /// Args:
    /// - `span`: Complete declaration span in this buffer.
    /// - `name`: Local declaration or normalized property name.
    /// - `kind`: Review category such as `class`, `function` or `get`.
    /// - `end`: Exclusive byte end of the header, within the declaration span.
    /// - `bases`: Written base classes and implemented interfaces.
    /// - `overload`: Whether a following definition can absorb this signature.
    ///
    /// Returns:
    /// Index of the declaration or its shared overload entry.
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

    /// Change the current lexical scope for nested syntax. Functions own their
    /// body uses. Classes and anonymous expressions retain the enclosing owner.
    ///
    /// Args:
    /// - `id`: Index of a declaration, or `None` for a local expression scope.
    ///
    /// Returns:
    /// The previous owner and scope to restore when leaving the body.
    fn enter(&mut self, id: Option<usize>) -> (usize, Scope) {
        let previous = (self.owner, self.scope);
        if let Some(i) = id {
            self.scope = Scope::Unit(i as u32);
            if self.f.units[i].kind != "class" {
                self.owner = i;
            }
        } else {
            self.scope = self.f.local_scope(&self.name(""));
        }
        previous
    }

    /// Keep declared upper bounds available to member lookup. A type parameter
    /// without a constraint remains unknown.
    ///
    /// Args:
    /// - `params`: Optional type parameters of the declaration in the current scope.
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

    /// Bind formal parameters for use in the body. Preserve written parameter
    /// and result types on named units and expose parameter properties as fields.
    /// Require annotations at named TypeScript boundaries. Omit these checks
    /// for JavaScript and for anonymous callbacks with contextual types.
    ///
    /// Args:
    /// - `params`: Formal parameters with patterns, modifiers and annotations.
    /// - `returns`: Written return annotation, if present.
    /// - `id`: Review unit to receive the signature, absent for an anonymous callback.
    /// - `class`: Enclosing class name for parameter properties, empty when inapplicable.
    fn signature(
        &mut self,
        params: &FormalParameters,
        returns: Option<&TSTypeAnnotation>,
        id: Option<usize>,
        class: &str,
    ) {
        let regular = params.items.iter().map(|p| {
            (
                p.pattern.span(),
                p.type_annotation.as_deref(),
                p.accessibility.is_some() || p.readonly,
            )
        });
        let rest = params
            .rest
            .iter()
            .map(|p| (p.rest.argument.span(), p.type_annotation.as_deref(), false));
        for (span, annotation, property) in regular.chain(rest) {
            let name = self.src(span);
            let ty = annotation.map_or("?", |a| self.src(a.type_annotation.span()));
            self.f.bind(self.name(name), ty.into());
            if let Some(i) = id {
                self.f.units[i].params.push((name.into(), ty.into()));
                if property && !class.is_empty() {
                    self.f.bind(join(class, name), ty.into());
                }
                if self.typed && annotation.is_none() {
                    self.f.lint.push((
                        span.start,
                        LintKind::Boundary,
                        format!("missing annotation for {name}"),
                    ));
                }
            }
        }
        if let Some(i) = id {
            let min_pos = params
                .items
                .iter()
                .filter(|p| !p.optional && p.initializer.is_none())
                .count() as u32;
            self.f.units[i].call_shape = Some(CallShape {
                min_pos,
                // JavaScript ignores extra trailing arguments, so an implementation
                // taking fewer parameters still satisfies a wider interface method.
                max_pos: None,
                kw_names: vec![],
                kw_only_names: vec![],
                required_kw: vec![],
                has_kwargs: true,
            });
            if let Some(ret) = returns {
                self.f.units[i].returns = self.src(ret.type_annotation.span()).into();
            } else {
                let unit = &self.f.units[i];
                if self.typed
                    && unit.kind != "set"
                    && !(unit.kind == "method" && unit.name.ends_with(".constructor"))
                {
                    self.f.lint.push((
                        params.span.end,
                        LintKind::Boundary,
                        format!("missing return annotation for {}", unit.name),
                    ));
                }
            }
        }
    }

    /// Index a function and its defaults and body. Named functions get a review
    /// unit, while anonymous callbacks keep the current owner. Methods bind
    /// `this` to the enclosing class.
    ///
    /// Args:
    /// - `x`: Parsed function, possibly a bodyless overload.
    /// - `span`: Range including the declaration that gives the function its name.
    /// - `name`: Local name, absent for an anonymous callback.
    /// - `kind`: Function, method or accessor kind.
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
        let before = self.enter(id);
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

    /// Keep arrow parameters local without introducing a new `this` binding.
    /// A named expression body can supply its declared return contract.
    ///
    /// Args:
    /// - `x`: Arrow function with block or expression body.
    /// - `span`: Declaration or callback span used for ownership.
    /// - `name`: Variable name for a named arrow, absent for an inline callback.
    fn arrow(&mut self, x: &ArrowFunctionExpression, span: Span, name: Option<&str>) {
        let id = name.map(|n| self.define(span, n, "function", x.body.span().start, vec![], false));
        let before = self.enter(id);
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

    /// Record a possible hand-over through a declared return type. Unannotated
    /// results create no such evidence.
    ///
    /// Args:
    /// - `span`: Span of the returned expression.
    /// - `i`: Index of the unit whose result annotation applies.
    fn returned(&mut self, span: Span, i: usize) {
        let ty = self.f.units[i].returns.clone();
        if !ty.is_empty() {
            self.site(span, SiteKind::Return, self.src(span), vec![ty]);
        }
    }

    /// Keep well-known symbol names within one component of a dotted unit ID.
    ///
    /// Args:
    /// - `key`: Class or interface member key.
    ///
    /// Returns:
    /// Unquoted key or bracketed internal spelling for recognized symbols.
    fn property_name(&self, key: &PropertyKey) -> String {
        let name = self.src(key.span()).trim_matches(['"', '\'']);
        match name {
            "Symbol.iterator" | "Symbol.asyncIterator" | "Symbol.toPrimitive" => {
                format!("[{}]", name.replace('.', "::"))
            }
            _ => name.to_string(),
        }
    }

    /// Use a common searchable spelling for ordinary, optional and literal-key calls.
    ///
    /// Args:
    /// - `expr`: Expression in callee position.
    ///
    /// Returns:
    /// Dotted lookup spelling for static keys, or normalized expression text.
    fn callee(&self, expr: &Expression) -> String {
        match expr {
            Expression::StaticMemberExpression(x) => {
                join(&self.callee(&x.object), x.property.name.as_str())
            }
            Expression::ComputedMemberExpression(x)
                if let Expression::StringLiteral(name) = &x.expression =>
            {
                join(&self.callee(&x.object), name.value.as_str().unwrap_or(""))
            }
            _ => self.src(expr.span()).replace("?.", "."),
        }
    }

    /// Retain nested uses while avoiding a second reference to the name already
    /// recorded by the enclosing call.
    ///
    /// Args:
    /// - `expr`: Callee expression whose receiver or computed key may itself execute code.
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

    /// Scan lines immediately preceding a class and its opening header line for
    /// inline `// codalu: implements Proto` or `/* codalu: implements Proto */`
    /// annotations.
    ///
    /// Args:
    /// - `class`: File-local qualified class name receiving any declared bindings.
    /// - `class_start`: Start byte of the class declaration (including decorators).
    /// - `body_start`: Start byte of the class body `{`.
    fn scan_implements_comments(&mut self, class: &str, class_start: u32, body_start: u32) {
        let mut scan_start = self.text[..class_start as usize]
            .rfind('\n')
            .map_or(0, |i| i + 1);
        while scan_start > 0 {
            let prev_end = scan_start - 1;
            let prev_start = self.text[..prev_end].rfind('\n').map_or(0, |i| i + 1);
            let line = self.text[prev_start..prev_end].trim();
            if line.starts_with("//") || line.starts_with("/*") || line.starts_with('*') {
                scan_start = prev_start;
            } else {
                break;
            }
        }
        let body_idx = (body_start as usize).min(self.text.len());
        let scan_end = self.text[body_idx..]
            .find('\n')
            .map_or(self.text.len(), |i| body_idx + i + 1);
        let mut offset = scan_start;
        for line in self.text[scan_start..scan_end].split_inclusive('\n') {
            let marker = line
                .find("//")
                .map(|i| (i, 2usize))
                .or_else(|| line.find("/*").map(|i| (i, 2usize)));
            if let Some((pos, prefix_len)) = marker {
                let raw_comment = line[pos + prefix_len..].trim_end_matches(['\r', '\n']);
                let comment = raw_comment.strip_suffix("*/").unwrap_or(raw_comment).trim();
                let lower = comment.to_ascii_lowercase();
                if let Some(rest) = lower
                    .strip_prefix("codalu:")
                    .map(|r| &comment[comment.len() - r.len()..])
                {
                    let rest = rest.trim();
                    let rest_lower = rest.to_ascii_lowercase();
                    if let Some(tail) = rest_lower
                        .strip_prefix("implements ")
                        .map(|r| &rest[rest.len() - r.len()..])
                    {
                        let start = (offset + pos) as u32;
                        let end = (offset + line.trim_end_matches(['\r', '\n']).len()) as u32;
                        for part in tail.split(',') {
                            let proto = part
                                .split_whitespace()
                                .next()
                                .unwrap_or("")
                                .trim_end_matches("*/")
                                .trim();
                            if !proto.is_empty() {
                                self.f.declared_bindings.push((
                                    class.to_owned(),
                                    proto.to_owned(),
                                    start,
                                    end,
                                ));
                            }
                        }
                    }
                }
            }
            offset += line.len();
        }
    }

    /// Index an object-type alias or structural intersection as a named protocol
    /// so classes matching its members participate in structural protocol matching.
    ///
    /// Args:
    /// - `x`: Type alias declaration supplying the name, span and type parameters.
    /// - `bases`: Referenced base interfaces or type aliases from an intersection.
    /// - `literals`: Object-type literal bodies contributing member signatures.
    fn define_structural_type<'a>(
        &mut self,
        x: &TSTypeAliasDeclaration<'a>,
        mut bases: Vec<String>,
        literals: &[&TSTypeLiteral<'a>],
    ) {
        bases.push("Protocol".into());
        let idx = self.define(
            x.span,
            x.id.name.as_str(),
            "class",
            x.type_annotation.span().start,
            bases,
            false,
        );
        let before = self.enter(Some(idx));
        self.bounds(x.type_parameters.as_deref());
        for lit in literals {
            for member in &lit.members {
                self.visit_ts_signature(member);
            }
        }
        (self.owner, self.scope) = before;
    }

    /// Attribute the access mode only to the selected member. In `a.b.x++`,
    /// `x` is read and written while `b` is only read.
    ///
    /// Args:
    /// - `span`: Member span to compare with the surrounding assignment or update.
    /// - `expr`: Normalized member access expression.
    fn member(&mut self, span: Span, expr: &str) {
        match self
            .access
            .filter(|(target, _)| *target == span)
            .map(|(_, op)| op)
        {
            Some(Mutation::Assign) => self.site(span, SiteKind::Write, expr, vec![]),
            Some(Mutation::Delete) => self.site(span, SiteKind::Delete, expr, vec![]),
            Some(Mutation::Update) => {
                self.site(span, SiteKind::Read, expr, vec![]);
                self.site(span, SiteKind::Write, expr, vec![]);
            }
            None => self.site(span, SiteKind::Read, expr, vec![]),
        }
    }
}

impl<'a> Visit<'a> for Collector<'_> {
    /// Record the local binding for each import. Only value imports and explicit
    /// side-effect imports can create runtime sites.
    ///
    /// Args:
    /// - `x`: Import statement, including default, namespace and type-only forms.
    fn visit_import_declaration(&mut self, x: &ImportDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        let runtime = x.import_kind != ImportOrExportKind::Type;
        if runtime && x.specifiers.as_ref().is_none_or(|s| s.is_empty()) {
            let link = self.link(source, "");
            self.site(x.span, SiteKind::Import, &link, vec![]);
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
                    SiteKind::Alias
                } else {
                    SiteKind::Import
                };
                self.site(sp.span(), kind, &link, vec![]);
            }
        }
    }

    /// Make named re-exports discoverable through their public names. Only
    /// value exports contribute runtime import sites.
    ///
    /// Args:
    /// - `x`: Re-export list and source module specifier.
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
                    if name == exported {
                        SiteKind::Import
                    } else {
                        SiteKind::Alias
                    },
                    &dest,
                    vec![],
                );
            }
        }
    }
    /// Keep public aliases connected to local declarations without turning
    /// type-only exports into value references.
    ///
    /// Args:
    /// - `x`: Local export list with optional renames.
    fn visit_export_named_declaration(&mut self, x: &ExportNamedDeclaration<'a>) {
        for sp in &x.specifiers {
            let name = self.src(sp.local.span());
            let exported = self.src(sp.exported.span());
            self.f.exports.insert(exported.into());
            if exported != name {
                self.f.alias_value(self.name(exported), name.into());
            }
            if x.export_kind != ImportOrExportKind::Type
                && sp.export_kind != ImportOrExportKind::Type
            {
                self.site(sp.span, SiteKind::Reference, name, vec![]);
            }
        }
    }
    /// Distinguish a named namespace export from a wildcard. Defer deciding
    /// which names a wildcard supplies until all modules are linked.
    ///
    /// Args:
    /// - `x`: Wildcard export with an optional exported namespace name.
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
            self.site(x.span, SiteKind::Import, &from, vec![]);
        }
    }
    /// Connect `default` to a named class, function or identifier. Give an
    /// anonymous default function its own searchable declaration.
    ///
    /// Args:
    /// - `x`: Default export and its declaration or expression.
    fn visit_export_default_declaration(&mut self, x: &ExportDefaultDeclaration<'a>) {
        self.f.exports.insert("default".into());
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
            self.f.alias_value(self.name("default"), name.into());
        }
        if let ExportDefaultDeclarationKind::FunctionDeclaration(f) = &x.declaration
            && f.id.is_none()
        {
            self.function(f, f.span, Some("default"), "function");
        } else {
            walk::walk_export_default_declaration(self, x);
        }
    }

    /// Index a named class with its bases and implemented interfaces. Attribute
    /// decorators and the base expression to the defining context. Anonymous
    /// classes are traversed without creating a class unit.
    ///
    /// Args:
    /// - `x`: Class declaration or expression, possibly decorated.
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
        let class_name = self.f.units[idx].name.clone();
        self.scan_implements_comments(&class_name, span.start, x.body.span.start);
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(base) = &x.heritage {
            self.visit_expression(&base.expression);
        }
        let before = self.enter(Some(idx));
        self.bounds(x.type_parameters.as_deref());
        self.visit_class_body(&x.body);
        (self.owner, self.scope) = before;
    }
    /// Expose interface members as structural contracts that a supplied value
    /// may have to honor. Include extended interfaces in the hierarchy.
    ///
    /// Args:
    /// - `x`: TypeScript interface and its written bases.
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
        let before = self.enter(Some(idx));
        self.bounds(x.type_parameters.as_deref());
        self.visit_ts_interface_body(&x.body);
        (self.owner, self.scope) = before;
    }
    /// Prevent absence of a named member from excluding a type whose index
    /// signature permits additional keys.
    ///
    /// Args:
    /// - `_signature`: Index signature. Its presence alone is sufficient here.
    fn visit_ts_index_signature(&mut self, _signature: &TSIndexSignature<'a>) {
        self.f.dynamic.insert(self.name(""));
    }
    /// Keep a bodyless interface method available as the declaration behind a
    /// structural obligation. Preserve optional markers and getter/setter kinds.
    ///
    /// Args:
    /// - `x`: Method signature with parameters and optional return annotation.
    fn visit_ts_method_signature(&mut self, x: &TSMethodSignature<'a>) {
        let kind = match x.kind {
            TSMethodSignatureKind::Get => "get",
            TSMethodSignatureKind::Set => "set",
            TSMethodSignatureKind::Method => "method",
        };
        let id = self.define(
            x.span,
            &self.property_name(&x.key),
            kind,
            x.span.end,
            vec![],
            false,
        );
        self.f.units[id].optional = x.optional;
        let before = self.enter(Some(id));
        self.signature(&x.params, x.return_type.as_deref(), Some(id), "");
        (self.owner, self.scope) = before;
    }
    /// Expose interface and object-type properties as structural contracts.
    /// Function-typed properties behave like methods; value properties become
    /// read-only accessors that class fields or getters satisfy.
    ///
    /// Args:
    /// - `x`: Property signature with key, optionality and type annotation.
    fn visit_ts_property_signature(&mut self, x: &TSPropertySignature<'a>) {
        let name = self.property_name(&x.key);
        if let Some(ta) = &x.type_annotation
            && let TSType::TSFunctionType(f) = &ta.type_annotation
        {
            let id = self.define(x.span, &name, "method", x.span.end, vec![], false);
            self.f.units[id].optional = x.optional;
            let before = self.enter(Some(id));
            self.bounds(f.type_parameters.as_deref());
            self.signature(&f.params, Some(&f.return_type), Some(id), "");
            (self.owner, self.scope) = before;
            return;
        }
        let ty = x
            .type_annotation
            .as_deref()
            .map_or("", |ta| self.src(ta.type_annotation.span()));
        self.f.bind(
            self.name(&name),
            if ty.is_empty() { "?".into() } else { ty.into() },
        );
        let id = self.define(x.span, &name, "get", x.span.end, vec![], false);
        self.f.units[id].optional = x.optional;
        self.f.units[id].returns = ty.into();
    }
    /// Index object-type aliases and structural intersections as named protocols,
    /// and retain non-generic aliases so type annotations expand through them.
    ///
    /// Args:
    /// - `x`: TypeScript `type Name = ...` declaration.
    fn visit_ts_type_alias_declaration(&mut self, x: &TSTypeAliasDeclaration<'a>) {
        match &x.type_annotation {
            TSType::TSTypeLiteral(lit) => {
                self.define_structural_type(x, vec![], &[lit.as_ref()]);
            }
            TSType::TSIntersectionType(inter) => {
                let mut bases = vec![];
                let mut literals = vec![];
                for ty in &inter.types {
                    match ty {
                        TSType::TSTypeReference(r) => {
                            bases.push(self.src(r.type_name.span()).to_owned());
                        }
                        TSType::TSTypeLiteral(lit) => literals.push(lit.as_ref()),
                        _ => {}
                    }
                }
                if !literals.is_empty() || bases.len() >= 2 {
                    self.define_structural_type(x, bases, &literals);
                } else {
                    let rhs = if x.type_parameters.is_some() {
                        "?"
                    } else {
                        self.src(x.type_annotation.span())
                    };
                    self.f
                        .type_aliases
                        .insert(self.name(x.id.name.as_str()), rhs.into());
                }
            }
            _ => {
                let rhs = if x.type_parameters.is_some() {
                    "?"
                } else {
                    self.src(x.type_annotation.span())
                };
                self.f
                    .type_aliases
                    .insert(self.name(x.id.name.as_str()), rhs.into());
            }
        }
    }
    /// Give a method or accessor its own unit. Preserve separate get and set
    /// operations and treat decorators as uses in the surrounding context.
    ///
    /// Args:
    /// - `x`: Class method including its key, decorators and callable signature.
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
    /// Make a field's annotation or initializer available to method lookup.
    /// When both exist, retain the initializer as potential contract evidence.
    ///
    /// Args:
    /// - `x`: Class field with optional type, value and decorators.
    fn visit_property_definition(&mut self, x: &PropertyDefinition<'a>) {
        let key = self.name(&self.property_name(&x.key));
        if let Some(ty) = &x.type_annotation {
            let ty = self.src(ty.type_annotation.span());
            self.f.bind(key, ty.into());
            if let Some(init) = &x.value {
                self.site(
                    x.span,
                    SiteKind::Assign,
                    self.src(init.span()),
                    vec![ty.into()],
                );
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

    /// Distinguish a direct decorator application from the calls that construct
    /// a decorator, retaining nested arguments in the latter case.
    ///
    /// Args:
    /// - `x`: Decorator on a declaration or member.
    fn visit_decorator(&mut self, x: &Decorator<'a>) {
        if matches!(x.expression, Expression::CallExpression(_)) {
            self.visit_expression(&x.expression);
        } else {
            self.site(
                x.span,
                SiteKind::Decorate,
                self.src(x.expression.span()),
                vec![],
            );
        }
    }
    /// Give a named declaration its own review unit and an anonymous callback
    /// its own lexical scope.
    ///
    /// Args:
    /// - `x`: Function declaration or expression.
    /// - `_flags`: Parser scope flags. Ownership here follows declaration syntax.
    fn visit_function(&mut self, x: &Function<'a>, _flags: ScopeFlags) {
        self.function(
            x,
            x.span,
            x.id.as_ref().map(|i| i.name.as_str()),
            "function",
        );
    }
    /// Keep inline callback bindings local while reporting their uses against
    /// the containing review unit.
    ///
    /// Args:
    /// - `x`: Arrow expression without a variable declaration supplying its name.
    fn visit_arrow_function_expression(&mut self, x: &ArrowFunctionExpression<'a>) {
        self.arrow(x, x.span, None);
    }
    /// Index a binding's type evidence and explicit claims. Make assigned
    /// functions searchable by the variable name. Retain simple top-level
    /// aliases for callers using a different spelling.
    ///
    /// Args:
    /// - `x`: Variable binding with optional annotation and initializer.
    fn visit_variable_declarator(&mut self, x: &VariableDeclarator<'a>) {
        let name = self.src(x.id.span());
        let key = self.name(name);
        if let Some(a) = &x.type_annotation {
            let ty = self.src(a.type_annotation.span());
            self.f.bind(key.clone(), ty.into());
            if let Some(expr) = &x.init {
                self.site(
                    x.span,
                    SiteKind::Assign,
                    self.src(expr.span()),
                    vec![ty.into()],
                );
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
                    self.f.alias_value(key.clone(), raw.into());
                }
                _ => {}
            }
            if x.type_annotation.is_none() || matches!(expr, Expression::NewExpression(_)) {
                self.f.bind(key, format!("={raw}"));
            }
            self.visit_expression(expr);
        }
    }
    /// Link a returned value to the declared result of its owner. A return in
    /// an anonymous callback can't supply its enclosing function's result.
    ///
    /// Args:
    /// - `x`: Return statement with or without a value.
    fn visit_return_statement(&mut self, x: &ReturnStatement<'a>) {
        if let Some(a) = &x.argument
            && matches!(self.scope, Scope::Unit(_))
        {
            self.returned(a.span(), self.owner);
        }
        walk::walk_return_statement(self, x);
    }
    /// Resolve the iterable outside the loop and bind a declared iteration
    /// variable to an element only while indexing the body.
    ///
    /// Args:
    /// - `x`: Iteration statement with a declaration or existing target.
    fn visit_for_of_statement(&mut self, x: &ForOfStatement<'a>) {
        self.visit_expression(&x.right);
        let previous = self.enter(None);
        if let ForStatementLeft::VariableDeclaration(decl) = &x.left {
            for d in &decl.declarations {
                self.f.bind(
                    self.name(self.src(d.id.span())),
                    format!("={}#iter", self.src(x.right.span())),
                );
            }
        }
        self.visit_statement(&x.body);
        (self.owner, self.scope) = previous;
    }

    /// Keep the call and its argument spellings as evidence for later lookup.
    /// Include nested receiver and argument uses without duplicating the callee.
    ///
    /// Args:
    /// - `x`: Call expression, including optional calls.
    fn visit_call_expression(&mut self, x: &CallExpression<'a>) {
        self.site(
            x.span,
            SiteKind::Call,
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
    /// Keep constructor arguments and nested uses so review can follow a
    /// construction to its class and any supplied contracts.
    ///
    /// Args:
    /// - `x`: Construction expression, including one without explicit arguments.
    fn visit_new_expression(&mut self, x: &NewExpression<'a>) {
        self.site(
            x.span,
            SiteKind::Call,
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
    /// Record `instanceof` as evidence of a concrete selection while preserving
    /// uses in both operands for every operator.
    ///
    /// Args:
    /// - `x`: Binary expression in the current review unit.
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
    /// Attach the asserted type and claim location to this expression so a
    /// reviewer can check an answer that depends on the assertion.
    ///
    /// Args:
    /// - `x`: TypeScript `as` expression and its underlying value.
    fn visit_ts_as_expression(&mut self, x: &TSAsExpression<'a>) {
        let key = self.name(self.src(x.span));
        self.f
            .bind(key.clone(), self.src(x.type_annotation.span()).into());
        self.f.claims.insert(key, x.span.start);
        self.visit_expression(&x.expression);
    }
    /// Keep assignments to `this` available across methods and retain the
    /// original lexical scope of each supplied value. A compound assignment
    /// both reads and writes its target.
    ///
    /// Args:
    /// - `x`: Simple or compound assignment in the current scope.
    fn visit_assignment_expression(&mut self, x: &AssignmentExpression<'a>) {
        let dest = self.src(x.left.span());
        let src = self.src(x.right.span());
        let key = if let Some(field) = dest.strip_prefix("this.") {
            let owner = &self.f.units[self.owner].name;
            join(owner.rsplit_once('.').map_or("", |p| p.0), field)
        } else {
            self.name(dest)
        };
        self.f.bind(key, format!("={}\0{src}", self.name("")));
        let old = self.access.replace((
            x.left.span(),
            if x.operator.is_assign() {
                Mutation::Assign
            } else {
                Mutation::Update
            },
        ));
        self.visit_assignment_target(&x.left);
        self.access = old;
        self.visit_expression(&x.right);
    }
    /// Treat the selected property as both read and written, without changing
    /// the access mode of its receiver.
    ///
    /// Args:
    /// - `x`: Prefix or postfix increment or decrement.
    fn visit_update_expression(&mut self, x: &UpdateExpression<'a>) {
        let old = self.access.replace((x.argument.span(), Mutation::Update));
        walk::walk_update_expression(self, x);
        self.access = old;
    }
    /// Distinguish deleting a property from reading its receiver. Other unary
    /// operators retain the surrounding access rules.
    ///
    /// Args:
    /// - `x`: Unary expression, possibly `delete`.
    fn visit_unary_expression(&mut self, x: &UnaryExpression<'a>) {
        if x.operator.as_str() == "delete" {
            let old = self.access.replace((x.argument.span(), Mutation::Delete));
            self.visit_expression(&x.argument);
            self.access = old;
        } else {
            walk::walk_unary_expression(self, x);
        }
    }
    /// Record an ordinary or optional access under the same member spelling
    /// and preserve any uses inside its receiver.
    ///
    /// Args:
    /// - `x`: Member expression with a statically named property.
    fn visit_static_member_expression(&mut self, x: &StaticMemberExpression<'a>) {
        self.member(
            x.span,
            &join(&self.callee(&x.object), x.property.name.as_str()),
        );
        self.visit_expression(&x.object);
    }
    /// Treat literal string keys as named accesses. Leave a diagnostic for
    /// computed keys and preserve uses in the object and key expressions.
    ///
    /// Args:
    /// - `x`: Bracket-style property access.
    fn visit_computed_member_expression(&mut self, x: &ComputedMemberExpression<'a>) {
        if let Expression::StringLiteral(name) = &x.expression {
            self.member(
                x.span,
                &join(&self.callee(&x.object), name.value.as_str().unwrap_or("")),
            );
        } else {
            self.f.lint.push((
                x.span.start,
                LintKind::DynamicLookup,
                "computed member name".into(),
            ));
        }
        walk::walk_computed_member_expression(self, x);
    }
    /// Keep potential value reads, including functions passed as callbacks.
    /// Exclude type-only and write-only uses when semantic information exists.
    ///
    /// Args:
    /// - `x`: Identifier reference in the parsed program.
    fn visit_identifier_reference(&mut self, x: &IdentifierReference<'a>) {
        if let Some(id) = x.reference_id.get() {
            let reference = self.scoping.get_reference(id);
            if reference.is_type() || !reference.is_read() {
                return;
            }
        }
        self.site(x.span, SiteKind::Reference, x.name.as_str(), vec![]);
    }
    /// Index a component reference once per JSX element and collect uses in
    /// its attributes. A lowercase standalone tag is treated as intrinsic.
    ///
    /// Args:
    /// - `x`: Opening or self-closing JSX tag with its attributes.
    fn visit_jsx_opening_element(&mut self, x: &JSXOpeningElement<'a>) {
        let tag = self.src(x.name.span());
        if tag.contains('.') || tag.starts_with(char::is_uppercase) {
            self.site(x.name.span(), SiteKind::Reference, tag, vec![]);
        }
        for a in &x.attributes {
            self.visit_jsx_attribute_item(a);
        }
    }
    /// Avoid duplicate component references by counting the opening tag alone.
    ///
    /// Args:
    /// - `_closing`: Matching closing tag, intentionally skipped.
    fn visit_jsx_closing_element(&mut self, _closing: &JSXClosingElement<'a>) {}
    /// Keep references inside type syntax out of the runtime site list.
    /// Declaration handlers collect annotations where needed for lookup.
    ///
    /// Args:
    /// - `_type`: Type syntax, intentionally skipped by the value visitor.
    fn visit_ts_type(&mut self, _type: &TSType<'a>) {}
    /// Keep whitespace-free qualified text as a possible reference,
    /// normalizing a colon separator. Ignore other strings.
    ///
    /// Args:
    /// - `x`: String literal encountered in expression syntax.
    fn visit_string_literal(&mut self, x: &StringLiteral<'a>) {
        if let Some(s) = x.value.as_str()
            && s.contains(['.', ':'])
            && !s.contains(char::is_whitespace)
        {
            self.site(x.span, SiteKind::NameInText, &s.replace(':', "."), vec![]);
        }
    }
}
