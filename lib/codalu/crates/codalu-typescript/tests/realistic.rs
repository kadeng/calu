//! Integration tests for [`codalu_typescript::check`] using in-memory `.ts` and
//! `.tsx` fixtures (including an unfinished edit). Nothing is read from disk,
//! resolved through `node_modules`, or executed by a JS runtime.

use std::path::Path;

use codalu_typescript::check;

/// A module with the forms of imports, exports, types, classes and statements that matter
/// for usage search.
const MODULE: &str = r#"
/// <reference types="node" />
import type { Shape } from "./shapes";
import defaultExport, { Circle as C, type Square } from "./shapes";
import * as path from "node:path";
import json from "./data.json" with { type: "json" };
import fs = require("fs");
export * from "./a";
export * as helpers from "./helpers";
export { C as Round, type Shape };
export type { Square as Box } from "./shapes";

declare const VERSION: string;
declare function external(name: string): void;
declare module "plugin" {
  export function install(): void;
}
declare global {
  interface Window { calu: unknown }
}

export interface Drawable<T = unknown> extends Base, Other<T> {
  readonly id: string;
  draw(context?: CanvasRenderingContext2D): void;
  [key: string]: unknown;
  new (x: number): Drawable<T>;
  <U>(value: U): U;
}

export type Handler<T> = T extends (infer U)[] ? (item: U) => void : never;
type Keys = keyof typeof defaults;
type Mapped = { readonly [K in Keys as `get${Capitalize<K>}`]?: () => unknown };

export enum Mode { Fast = 1, Slow = "slow" }
export const enum Flag { A, B }

export namespace Geometry.Planar {
  export function area(shape: Shape): number { return 0; }
  export class Point { constructor(public x: number, private readonly y = 0) {} }
}

function overloaded(x: string): string;
function overloaded(x: number): number;
function overloaded(x: any): any { return x; }

@sealed
export abstract class Canvas<T extends Shape = Shape> extends Base<T> implements Drawable<T>, Disposable {
  static #count = 0;
  declare readonly brand: unique symbol;
  private shapes: T[] = [];
  handler = (shape: T): void => { shape.draw(); };
  accessor name = "canvas";
  static { Canvas.#count++; }

  constructor(protected readonly context: Context, ...rest: T[]) { super(); }

  abstract resize(width: number, height: number): void;
  get size(): number { return this.shapes.length; }
  set size(value: number) {}
  @log() async *render(this: Canvas<T>, { scale = 1, ...options }: Options = {}): AsyncGenerator<T> {
    for await (const shape of this.stream()) {
      shape?.draw?.();
      yield shape!;
    }
    const callback = this.shapes[0].draw.bind(this);
    const value = <T>(options as unknown) satisfies object;
    using resource = acquire();
    label: for (const [key, entry] of Object.entries(options)) { if (!entry) continue label; }
  }
  [Symbol.iterator]() { return this.shapes[Symbol.iterator](); }
  ["computed" + 1](): void {}
}

export default function main(argv: readonly string[] = process.argv): asserts argv is string[] {
  const lazy = () => import("./lazy");
  const tagged = html`<p>${argv.length}</p>`;
  const optional = argv?.[0] ?? "default";
  const big = 1_000n ** 2n;
  const pattern = /ab+c/gu.test(optional) ? 1 : 2;
  const object = { main, [optional]: 1, method() {}, get x() { return 1; }, async *gen() {}, ...argv };
}

module.exports = { main };
"#;

/// A component with JSX and a generic arrow-free signature, as `.tsx` files have them.
const COMPONENT: &str = r#"
export function App<T,>({ items, ...rest }: Props<T>) {
  const [state, setState] = useState<number | null>(null);
  return (
    <Layout title={`n=${items.length}`} {...rest}>
      {items.map((item) => <Row key={item.id} item={item} onClick={() => setState(1)} />)}
      <>
        <input disabled value={state ?? ""} />
        text &amp; more
      </>
    </Layout>
  );
}
"#;

/// A file in the middle of an edit: one call is not closed.
const HALF_WRITTEN: &str = r#"
export function before() {}
export class Half {
  method() {
    return compute(1,
  }
}
export function after() {}
"#;

/// Verify that `MODULE` parses with no errors (`fatal == false`) and lists
/// ambient declarations, interfaces, types, enums, dotted namespace segments
/// and their members, overload signatures, classes, and default functions in
/// source order. Variable declarations (`declare const VERSION`) and class
/// members are not in the list, because `check` omits them.
#[test]
fn a_realistic_module_parses_clean_and_gives_every_declaration() {
    let checked = check(MODULE, Path::new("module.ts")).unwrap();
    assert_eq!(checked.problems, []);
    assert!(!checked.fatal);
    assert_eq!(
        checked.definitions,
        [
            "external",
            "plugin",
            "install",
            "Window",
            "Drawable",
            "Handler",
            "Keys",
            "Mapped",
            "Mode",
            "Flag",
            "Geometry",
            "Planar",
            "area",
            "Point",
            "overloaded",
            "overloaded",
            "overloaded",
            "Canvas",
            "main",
        ]
    );
}

/// Verify that `COMPONENT` parses cleanly as `.tsx` and lists the top-level
/// `App` component.
#[test]
fn a_component_with_jsx_parses_clean() {
    let checked = check(COMPONENT, Path::new("app.tsx")).unwrap();
    assert_eq!(checked.problems, []);
    assert_eq!(checked.definitions, ["App"]);
}

/// Verify that an unclosed call in `HALF_WRITTEN` triggers a fatal Oxc parse
/// error (`fatal == true`) and returns an empty declaration list.
#[test]
fn a_half_written_file_gives_no_declarations() {
    let checked = check(HALF_WRITTEN, Path::new("half.ts")).unwrap();
    assert!(!checked.problems.is_empty());
    assert!(checked.fatal);
    assert_eq!(checked.definitions, Vec::<String>::new());
}
