# Calu-side integration notes (`CALU_TODO.md`)

> Superseded by [CALU_INTEGRATION_DESIGN.md](CALU_INTEGRATION_DESIGN.md), which plans the
> integration against Calu's present code. These notes stay as the short "what and why".

High-level **"what and why"** notes for wiring `lib/codalu` into Calu once the active Calu
fork merges back into `main`. Intentionally avoids Calu source-level plans (files, line
numbers, or internal class wiring may change in the fork); references into `lib/codalu`
are specific because Codalu is developed independently here.

See [DESIGN_FINAL.md](DESIGN_FINAL.md) for Codalu's full specification and
[TODO.md](TODO.md) for Codalu-internal status.

---

## 1. Run Codalu in shadow (`track`) mode before touching enforcement

- **What:** Run Codalu alongside Calu's existing reference-finding pipeline during live
  sessions and log disagreements (callers only Calu found, callers only Codalu found,
  `coverage_gaps`, pending `protocol_matches`, and latency) without changing which callers
  get enforced.
- **Why:** Enforcement stays safe on the existing search while we verify zero real misses
  on live edits. Always treat a worker timeout, crash, or non-empty `coverage_gaps` as
  incomplete and fall back to the existing broad search.
- **Codalu side:** Use `codalu serve` over JSON-RPC 2.0 (`open`, `view`, `changes`,
  `impact`, `bindings`, `outline`, `release`). A standalone, additive reference-index
  adapter sketch already exists in `src/calu/refindex/codalu.py` (`CodaluIndex`,
  `ProtocolVerdictCache`, `compare_indexes`) and can be adapted to whatever refindex
  interface Calu has after the fork merges.

## 2. Supply two views and project scopes per checkout

- **What:** Maintain one long-lived `codalu serve` worker per checkout (or worktree) and
  compare two immutable views on each review batch: `old` = last judged state, `new` =
  current state (`view(base=old, files=...)` for overlays or `view(base=old)` for disk
  refreshes). Pass checkout-relative `analysis` / `source_roots` / `exclude` scopes
  (explicitly excluding nested or hidden git worktrees such as `.worktrees/`, build
  artifacts, `node_modules`, `target/`, and gitignored directories) and optional
  `search_roots` (for example the project's virtualenv `site-packages`, which Codalu now
  loads on demand without stdlib gap storms).
- **Why:** Comparing `old` and `new` catches edits that change behavior without touching
  callers (re-export swaps, base-class changes, deleted definitions, and protocol
  decouplings). Reusing one worker keeps single-file body refreshes under ~10 ms.

## 3. Add the LLM Protocol Oracle and verdict cache

- **What:** When Codalu surfaces unjudged structural matches in `protocol_matches` (on
  `changes`, `bindings`, or `impact`), ask a small LLM oracle **once per `(provider,
  protocol)` pair**: *"Does class `X` actually implement protocol `P` (explicitly or
  implicitly), or is the signature overlap coincidental (like `Deck.draw` vs
  `Drawable.draw`)?"* Cache the verdict (`bound` vs `unrelated`) keyed by provider and
  protocol content hashes, and pass cached verdicts back to Codalu via `declared_bindings`
  and `excluded_bindings` on `open` / `view`.
- **Why:** Lets Codalu handle duck typing cleanly without chasing arbitrary indirect
  dataflow or spamming per-call-site LLM checks. Confirmed pairs get checked once against
  the protocol's contract; unrelated pairs get ruled out at protocol call sites. (Inline
  `# codalu: implements Proto` / `// codalu: implements Proto` comments in source also
  bind directly with zero oracle calls.)

## 4. Handle `protocol_unmatches` (decoupling reviews)

- **What:** Watch `protocol_unmatches` in Codalu's `changes(old, new)` reply. When a class
  that was bound to a protocol (or previously matched it) stops matching — because a method
  was deleted, renamed, or changed signature — trigger a non-local consistency review that
  traces where instances of that class are constructed, passed, or stored, and checks
  whether callers still rely on the old protocol. Invalidate cached oracle verdicts for
  that provider.
- **Why:** A decoupling edit breaks an implicit contract that local caller lookup on the
  edited method alone can miss (especially when the method was deleted or its callers only
  referenced the protocol type).

## 5. Bulk-prefilter `unknown` sites before full honesty reviews

- **What:** Every `unknown` site from Codalu carries `review: true` (there's no silent
  `review: false` tier). When a query returns many `unknown` sites (for example an untyped
  receiver on a common method name), pass them in batches with a few lines of surrounding
  context to Calu's cheap match judge first, and only run full honesty reviews on sites the
  prefilter can't dismiss.
- **Why:** Preserves recall (nothing is silently dropped) while keeping full-reviewer token
  cost low on untyped Python code.

## 6. Follow decorator `on_definition` targets and obligations

- **What:**
  - When a decorator (or its inner wrapper function) changes contract, Codalu reports
    decorator sites with `on_definition: "<decorated unit>"` (while `owner` is the
    enclosing module, since decorators run at import time). Calu should queue the
    **decorated unit** (`on_definition`) for honesty re-review — not only the module's
    import-time code — because the decorator's new runtime behavior applies on every call
    to that decorated unit.
  - When a protocol or inheritance obligation breaks, report the conflict once on the edit
    that broke it (Codalu's `conflict_unit(changes, obligation)` helper in
    `lib/codalu/python/codalu.py` identifies the single changed endpoint when unambiguous)
    rather than marking every caller of the protocol.
- **Why:** Matches the updated honesty rules in `CODE_HONESTY_EXPLAINER.md` and
  `honesty-rules.md` for decoration, forwarding, and protocol agreements.

## 7. Binary discovery, packaging, and `doctor` diagnostics

- **What:** Decide how the `codalu` Rust binary is distributed/located in Calu installs and
  dev containers (PATH binary, configured path setting, or bundled wheel binary), and
  report its availability, version, and active mode in `calu doctor`.
- **Why:** Keeps setup friction-free across host installs and dev containers while allowing
  graceful fallback when the binary isn't present.
