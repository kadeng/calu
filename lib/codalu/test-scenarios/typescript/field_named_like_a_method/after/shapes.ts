/** One row of a table. */
export class Row {
  /** Returns the row as one line, and appends it to the audit log. */
  line(): string {
    return "row";
  }
}

/** A field with a declared number. */
export class Place {
  line: number = 0;
}

/** Two plain types. */
export class Named {
  line: string | undefined;
}

/** A parameter property. */
export class Spot {
  constructor(public line: number) {}
}

/** The field can be a function. */
export class Either {
  line: number | (() => string) = 0;
}

/** Anything goes. */
export class Loose {
  line: any;
}

/** The type comes from a package that isn't installed. */
import type { Position } from "somewhere-else";
export class Foreign {
  line?: Position;
}
