import { open } from "./store";

/** Read a value of the main database. */
export function mainDatabase(): string {
  return open().database.get("a");
}
/** Read a setting. */
export function setting(): string | undefined {
  return open().settings.get("b");
}
/** Read from whatever is given. */
export function anything(source: any): string {
  return source.get("c");
}
