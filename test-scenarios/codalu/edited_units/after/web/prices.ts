import { send } from "./mail";

const LIMIT = 100;

/** A price in cents. */
export class Price {
  constructor(public cents: number) {}

  /** Returns the price as text. */
  text(): string {
    send("somebody asked for a price");
    return String(this.cents);
  }

  /** Returns the price in whole euros, rounded down. */
  rounded(): number {
    return Math.floor(this.cents / 100);
  }

  /** Returns the price for a label. */
  label(): string {
    return this.text() + " ct";
  }
}

/** Returns a lower price. */
export function discount(price: Price, percent: number): Price {
  return new Price(price.cents - LIMIT);
}

/** Returns the tax in cents. */
export function tax(price: Price): number {
  return Math.floor(price.cents / 5);
}
