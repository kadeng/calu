import { save } from "./store";

const first = save("started");

export class Recorder {
  private last = "";

  /** Keep one record. */
  keep(record: string): void {
    const stored = (text: string) => save(text);
    this.last = stored(record);
  }

  get latest(): string {
    return this.last;
  }

  set latest(record: string) {
    this.last = save(record);
  }
}

/** Does not use it. */
export function idle(): string {
  return first;
}
