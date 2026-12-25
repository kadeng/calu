import type { Closeable } from "remotelib";

/** Something with a key. */
export interface Keyed {
  /** The key. */
  key: string;
}

/** A row of the database. */
export interface Row {
  /** Unique in the table. */
  id: string;
  /** Shown to people. */
  label: string;
  /** Set for a deleted row. */
  gone?: boolean;
}

/** A row's mark. It has an `id` too, but no label. */
export interface Mark {
  /** The marked row. */
  id: string;
  /** Who marked it. */
  author: string;
}

/** Keeps values. */
export class Database {
  /** How many values it keeps. */
  readonly size = 0;
  /** Open the database. */
  constructor(readonly path: string) {}
  /** Look a value up. */
  get(key: string): string {
    return key;
  }
  /** Read the start of the file. */
  read(size: number): string {
    return String(size);
  }
  /** Open the default database. */
  static usual(): Database {
    return new Database("usual");
  }
}

/** A read-only copy with a lookup of its own. */
export class Replica extends Database {
  /** Look a value up in the copy. */
  override get(key: string): string {
    return key + "!";
  }
}

/** Closes files. It inherits nothing from the library's interface. */
export class Files implements Closeable {
  /** Look a file up. */
  get(key: string): string {
    return key;
  }
  /** Close all files. */
  close(): void {}
}

/** A map with settings. */
export class Settings extends Map<string, string> {
  /** Look a setting up. */
  override get(key: string): string | undefined {
    return super.get(key);
  }
}

/** The stages of a job. */
export enum Stage {
  Open,
  Closed,
}

/** Run the job. */
export function run(): void {}
