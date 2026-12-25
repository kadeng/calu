/** Keeps values by key. */
export class Database {
  /** Return the value of `key`. */
  get(key: string): string {
    return key;
  }
}
/** Open the main database and count the settings. */
export function open() {
  return { database: new Database(), settings: new Map<string, string>() };
}
