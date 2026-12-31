import { connect, type Readable } from "remotelib";
import * as remote from "remotelib";
import { Database, Replica, Settings, Stage, run as start, type Mark, type Row } from "./store";

const seen = new Map([["a", 1]]);
const pool = { main: new Database("m"), copy: new Replica("c"), remote: connect(), settings: new Settings() };
const either = Math.random() > 0.5 ? new Database("x") : new Map<string, string>();
const other = Math.random() > 0.5 ? new Settings() : pool.main;
const mixed = Object.assign(new Database("y"), { get: (key: string) => key });
interface Lookup {
  /** Look something up. */
  (key: string): string;
}
class Shelf {
  /** Look a book up. */
  readonly get: Lookup = (key) => key;
}
interface Route extends Lookup {
  path: string;
}
interface Tag {
  tag: string;
}
const wide = { get: (key: string) => key, close: () => {} };
const narrow: { get(key: string): string } = pool.main;

export function lookups(loose: any, source: Readable): void {
  seen.get("library map");
  pool.remote.get("library class");
  pool.settings.get("class below a library class");
  pool.main.get("the class");
  pool.copy.get("subclass with its own");
  pool
    // get
    ?.main!
    .get("over several lines");
  either.get("one of two");
  other.get("two classes");
  new Shelf().get("property with a signature of its own");
  either.get; // "read without a call"
  mixed.get("intersection");
  wide.get("object with more members");
  narrow.get("object type the class fits");
  loose.get("any");
  source.read(1); // "library interface the class fits"
}

export function rows(all: Row[], marks: Mark[], short: { id: string }[], long: { id: string; at: number }[]): string[] {
  const [first] = all;
  const { id } = first!; // "destructured row"
  return [
    id,
    first!.id + "a row",
    marks[0]!.id + "another interface",
    short[0]!.id + "type literal the row fits",
    long[0]!.id + "type literal with more",
  ];
}

export function functions(run: number, jobs: { run: () => void }, later: () => void): void {
  console.log(run, "number");
  jobs.run(); // "property that may hold it"
  start(); // "the function"
  remote.run(later); // "library function"
  const event = { run: later };
  event.run(); // "callback"
}

export function callables(route: { run: Route }, tagged: { run: Tag }, list: { run: () => string[] }, all: { run: (() => void)[] }): unknown[] {
  const found = [];
  { const { run } = route; found.push(run); } // "interface with an inherited signature"
  { const { run } = tagged; found.push(run); } // "interface without a signature"
  { const { run } = list; found.push(run); } // "function that returns an array"
  { const { run } = all; found.push(run); } // "array of functions"
  return found;
}

export function construct(Kind: typeof Database, Other: new (path: string) => object, make: (path: string) => object): void {
  new Database("the constructor");
  new Replica("subclass without its own");
  new Kind("value of the class");
  new Other("some class");
  new Map([["library class", 1]]);
  make("a function");
  Database.usual(); // "static method"
}

export function stages(stage: Stage): boolean {
  return stage === Stage.Open; // "member of the enum"
}
