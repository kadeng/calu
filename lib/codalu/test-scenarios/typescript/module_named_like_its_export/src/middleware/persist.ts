/** Keeps the state. */
export function persist(state: number): number {
  return createStorage(state).read();
}

export class Box {
  constructor(private value: number) {}
  read(): number {
    return this.value;
  }
}

/** Creates a storage. */
export function createStorage(value: number): Box {
  return new Box(value);
}
