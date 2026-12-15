//! Oxc extraction for named declarations and calls.
use codalu_core::{Facts, Unit, join};
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_span::{GetSpan, SourceType, Span};
use oxc_syntax::scope::ScopeFlags;
use std::path::Path;

/// Collect facts for a JS/TS module, retaining text hits if Oxc fails.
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
    let mut v = Collector {
        text,
        f: Facts::new(text),
        owner: 0,
    };
    v.visit_program(&parsed.program);
    v.f.finish(text)
}
struct Collector<'s> {
    text: &'s str,
    f: Facts,
    owner: usize,
}
impl<'s> Collector<'s> {
    fn src(&self, s: Span) -> &'s str {
        &self.text[s.start as usize..s.end as usize]
    }
    fn name(&self, n: &str) -> String {
        join(&self.f.units[self.owner].name, n)
    }
    fn define(
        &mut self,
        s: Span,
        n: &str,
        kind: &'static str,
        end: u32,
        bases: Vec<String>,
    ) -> usize {
        let before = self.text[..s.start as usize]
            .trim_end()
            .trim_end_matches("export")
            .trim_end();
        let doc = if before.ends_with("*/") {
            before
                .rfind("/**")
                .map(|i| &before[i..])
                .filter(|d| d.matches("*/").count() == 1)
                .unwrap_or("")
        } else {
            ""
        };
        self.f.define(
            Unit {
                name: self.name(n),
                kind,
                start: s.start,
                end: s.end,
                signature: self.text[s.start as usize..end as usize].trim().into(),
                doc: doc.into(),
                bases,
                ..Default::default()
            },
            self.text,
        )
    }
    fn function(&mut self, x: &Function, n: &str, kind: &'static str, s: Span) -> usize {
        let idx = self.define(
            s,
            n,
            kind,
            x.body.as_ref().map_or(s.end, |b| b.span.start),
            vec![],
        );
        let id = self.f.units[idx].name.clone();
        self.f
            .bind(join(&id, "this"), self.f.units[self.owner].name.clone());
        for p in &x.params.items {
            let name = self.src(p.pattern.span());
            let ty = p
                .type_annotation
                .as_ref()
                .map_or("?", |a| self.src(a.type_annotation.span()));
            self.f.units[idx].params.push((name.into(), ty.into()));
            self.f.bind(join(&id, name), ty.into());
        }
        if let Some(a) = &x.return_type {
            self.f.units[idx].returns = self.src(a.type_annotation.span()).into();
        }
        idx
    }
}
impl<'a> Visit<'a> for Collector<'_> {
    fn visit_class(&mut self, x: &Class<'a>) {
        let old = self.owner;
        if let Some(id) = &x.id {
            self.owner = self.define(
                x.span,
                id.name.as_str(),
                "class",
                x.body.span.start,
                x.heritage
                    .iter()
                    .map(|e| self.src(e.expression.span()).into())
                    .collect(),
            );
        }
        walk::walk_class(self, x);
        self.owner = old;
    }
    fn visit_ts_interface_declaration(&mut self, x: &TSInterfaceDeclaration<'a>) {
        let old = self.owner;
        self.owner = self.define(
            x.span,
            x.id.name.as_str(),
            "class",
            x.body.span.start,
            vec!["Protocol".into()],
        );
        walk::walk_ts_interface_declaration(self, x);
        self.owner = old;
    }
    fn visit_ts_method_signature(&mut self, x: &TSMethodSignature<'a>) {
        self.define(x.span, self.src(x.key.span()), "method", x.span.end, vec![]);
    }
    fn visit_method_definition(&mut self, x: &MethodDefinition<'a>) {
        let old = self.owner;
        let k = match x.kind {
            MethodDefinitionKind::Get => "get",
            MethodDefinitionKind::Set => "set",
            _ => "method",
        };
        self.owner = self.function(&x.value, self.src(x.key.span()), k, x.span);
        walk::walk_method_definition(self, x);
        self.owner = old;
    }
    fn visit_function(&mut self, x: &Function<'a>, flags: ScopeFlags) {
        let old = self.owner;
        if let Some(id) = &x.id {
            self.owner = self.function(x, id.name.as_str(), "function", x.span);
        }
        walk::walk_function(self, x, flags);
        self.owner = old;
    }
    fn visit_variable_declarator(&mut self, x: &VariableDeclarator<'a>) {
        let n = self.name(self.src(x.id.span()));
        if let Some(a) = &x.type_annotation {
            self.f
                .bind(n.clone(), self.src(a.type_annotation.span()).into());
        }
        if let Some(expr) = &x.init {
            let raw = self.src(expr.span()).trim_start_matches("new ");
            if x.type_annotation.is_none() || matches!(expr, Expression::NewExpression(_)) {
                self.f.bind(n, format!("={raw}"));
            }
            if let Some(a) = &x.type_annotation {
                self.f.site(
                    self.owner,
                    x.span.start,
                    x.span.end,
                    "assign",
                    raw,
                    vec![self.src(a.type_annotation.span()).into()],
                );
            }
        }
        walk::walk_variable_declarator(self, x);
    }
    fn visit_import_declaration(&mut self, x: &ImportDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        let mut raw = source.trim_start_matches("./");
        let mut dots = String::from(".");
        while let Some(t) = raw.strip_prefix("../") {
            dots.push('.');
            raw = t;
        }
        if !source.starts_with('.') {
            dots.clear();
        }
        let module = format!("{dots}{}", raw.trim_end_matches(".js").replace('/', "."));
        for sp in x.specifiers.iter().flatten() {
            let (local, name) = match sp {
                ImportDeclarationSpecifier::ImportSpecifier(i) => (
                    i.local.name.as_str(),
                    join(&module, self.src(i.imported.span())),
                ),
                ImportDeclarationSpecifier::ImportNamespaceSpecifier(i) => {
                    (i.local.name.as_str(), module.clone())
                }
                ImportDeclarationSpecifier::ImportDefaultSpecifier(i) => {
                    (i.local.name.as_str(), join(&module, i.local.name.as_str()))
                }
            };
            self.f.alias(self.name(local), name.clone());
            self.f.site(
                self.owner,
                x.span.start,
                x.span.end,
                if codalu_core::resolve::last(&name) == local {
                    "import"
                } else {
                    "alias"
                },
                &name,
                vec![],
            );
        }
    }
    fn visit_call_expression(&mut self, x: &CallExpression<'a>) {
        self.f.site(
            self.owner,
            x.span.start,
            x.span.end,
            "call",
            self.src(x.callee.span()),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).trim_start_matches("new ").into())
                .collect(),
        );
        for a in &x.arguments {
            self.visit_argument(a);
        }
    }
    fn visit_new_expression(&mut self, x: &NewExpression<'a>) {
        self.f.site(
            self.owner,
            x.span.start,
            x.span.end,
            "call",
            self.src(x.callee.span()),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        for a in &x.arguments {
            self.visit_argument(a);
        }
    }
    fn visit_static_member_expression(&mut self, x: &StaticMemberExpression<'a>) {
        let tail = self.text[x.span.end as usize..].trim_start();
        let kind = if tail.starts_with('=') && !tail.starts_with("==") {
            "write"
        } else {
            "read"
        };
        self.f.site(
            self.owner,
            x.span.start,
            x.span.end,
            kind,
            self.src(x.span),
            vec![],
        );
        self.visit_expression(&x.object);
    }
    fn visit_identifier_reference(&mut self, x: &IdentifierReference<'a>) {
        self.f.site(
            self.owner,
            x.span.start,
            x.span.end,
            "reference",
            x.name.as_str(),
            vec![],
        );
    }
}
