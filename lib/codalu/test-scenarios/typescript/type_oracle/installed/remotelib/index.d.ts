/** A client of a remote service. */
export declare class Client {
  /** Fetch a value over the network. */
  get(key: string): string;
  /** Close the connection. */
  close(): void;
}
/** Anything that can be closed. */
export interface Closeable {
  close(): void;
}
/** Anything that can be read from. */
export interface Readable {
  read(size: number): string;
}
/** Connect to the service. */
export declare function connect(): Client;
/** Run a task later. */
export declare function run(task: () => void): void;
