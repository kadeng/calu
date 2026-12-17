export interface Alpha { run(): void }
export interface Gen<T> { get(k: T): void }
export interface Multi<K, V> { put(k: K, v: V): void }

/** codalu: implements Alpha */
export class OneLineDoc { run(): void { return } }

/*
  codalu: implements Alpha;
*/
export class StarlessBlock { run(): void {} }

// codalu: implements	Gen<string>, Multi<string, number>;
export
class MultilineGeneric {
    get(k: string): void {}
    put(k: string, v: number): void {}
}
