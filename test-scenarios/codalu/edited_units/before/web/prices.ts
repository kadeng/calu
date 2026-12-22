import { send } from "./mail";

const LIMIT = 10;

/** A price in cents. */
export class Price {
  constructor(public cents: number) {}

  /** Returns the price as text. */
  text(): string {
    return String(this.cents);
  }

  /** Returns the price in euros. */
  rounded(): number {
    return Math.floor(this.cents / 100);
  }

  /** Returns the price for a label. */
  label(): string {
    return this.text() + " ct";
  }
}

/** Returns a lower price. */
export function discount(price: Price): Price {
  return new Price(price.cents - LIMIT);
}

/** A price of last year. */
export class Old {
  /** Returns nothing. */
  text(): string {
    return "";
  }
}
