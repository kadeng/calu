# Codalu engineering and testing rules

Codalu's job is code-honesty recall: an unchanged caller that could be affected by an edit
must either be reported as `reaches`/`covered`, or surfaced as `unknown` or a `coverage_gap`
so a reviewer looks at it. A silent false negative (`ruled_out` or omitted with no gap) is
worse than `unknown`.

## Soundness invariants

- **Never rule out what you did not model.** If an AST node, pattern binding, assignment
  target, import form, `impl` target, generic bound, or config construct is not handled,
  never silently skip it while leaving an earlier binding or narrower type as the sole
  truth. Taint the affected variable/receiver with `?` (`unknown`) or emit a `coverage_gap`.
  Empty literals (`[]`, `{}`) must still carry an unknown element type rather than an empty
  type vector that vanishes in unions.
- **Resolve symbols and AST structure; do not string-match raw syntax.** Never decide
  language semantics with `last(name) == ...`, `signature.contains(...)`/`split_once(...)`,
  fixed path-segment counts, raw filename prefixes, or `expr.contains('.')`. Resolve through
  imports, aliases, and parser AST nodes so aliased imports (`import typing as t`,
  `pyo3::prelude::*`), renamed re-exports, and non-default filenames work identically to the
  bare form.
- **Keep `codalu-core` language-neutral.** Before adding a syntax rule to `codalu-core`
  (brackets, delimiters like `#` or `?`, `await`, container names, utility types), check how
  Python, TypeScript/JavaScript, Rust, and Kotlin each represent it. Do not let one language's
  token convention corrupt another's (for example `#2` duplicate suffixes colliding with JS
  `#private` methods, or `[]` unwrapping missing TS `<>`).
- **Propagate to a fixed point, independent of file order.** Graph passes (re-exports,
  type aliases, protocol transfers, `relevant_files_for_types`, blanket bounds, impl linking)
  must iterate to a fixed point (within their depth/budget cap) rather than making a single
  pass over files. Query results must not change when files are renamed.
- **Honor lexical scope and declaration kinds.**
  - Assignments, closures, loops, pattern bindings (`match`, `if let`, destructuring, `:=`),
    and `nonlocal`/`global` must bind or shadow in the scope the language specifies.
  - Non-binding re-exports (such as TS `export { x } from "./other"`) must not pollute
    local module scope.
  - Member lookups, protocol matching, and `super` dispatch must match by member kind
    (`get`/`set`/`delete`/method/static/inherent vs. trait), never assume only one unit
    exists per `(class, name)`, and work regardless of declaration order (`set` before `get`).
- **Incremental `View::refresh` and `Layout::restore_links` must match cold `open`.**
  Whenever any linker, dependency seeder, or resolver pass reads a field of `Facts` or
  `Unit` (including `value_aliases`, `unit.signature`, `uses`/`sites`, function-local
  `types`, `bases`, `decorators`), that field must participate in cache invalidation.
- **Validate inputs strictly.** Reject unknown protocol fields (`deny_unknown_fields`) and
  invalid option values consistently across both `serve` and CLI `query`; do not silently
  fall back to defaults or silently ignore unmatched glob/symlink/BOM/encoding edge cases.

## Testing rules (preventing narrow overfitting)

- **Test perturbations, not only the minimal happy path.** For every language feature or bug
  fix, include variations that defeat narrow implementations:
  1. **Aliasing & indirection:** aliased imports, cross-file splits, and 2+ hop re-exports
     or type aliases (never test only same-file bare names).
  2. **Confounders that trigger `ruled_out`:** include a prior binding of a different type
     or an outer same-named symbol so a missed branch fails loudly as `ruled_out` instead of
     silently passing via fallback.
  3. **Order and syntax variants:** reversed declaration order (`set` before `get`), union /
     optional wrappers (`A | None`, `Promise<A | null>`, `T: Trait + Send`), compound
     receivers (`Op()(x)`, `items[0](x)`, `self.factory()`), and multiline/comment forms.
  4. **Incremental parity:** if the change touches linking, dependency seeding, `Facts`, or
     `View::refresh`, add an overlay/refresh edit that mutates the new state and verify
     `impact`, `callees`, `bindings`, `changes`, `coverage_gaps`, and `lint` all match a
     fresh `open`.
- **Assert exact sets and exact answers.**
  - Assert the exact answer (`reaches`, `covered`, `ruled_out`, `unknown`), never a
    disjunction like `("reaches", "unknown")`.
  - Check full site sets (including multiple sites inside the same owner) and unexpected
    extra callers — do not rely only on single-owner `assertIn`.
  - Assert both gap paths and gap causes, and assert `claim` / `lint` output whenever a
    feature involves type claims, dynamic lookup, or `duck_types`.
- **Syntax `check()` tests do not prove support.** `codalu-*/tests/realistic.rs` only tests
  parsing. Any construct claimed as supported must be exercised end-to-end through
  `extract` + `View`.
