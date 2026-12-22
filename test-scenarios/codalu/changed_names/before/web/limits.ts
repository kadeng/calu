/** The limits of the shop. They apply to every order. */
import { low as rate } from "./tax";

export const limits = {
  // Pieces, not kinds.
  items: 10,
  price: 500,
};
let width = 80;

/** Say whether an order may hold this many items. */
export function fits(count: number): boolean {
  return count <= limits.items;
}

/** Return the price with the low tax. */
export const gross = (price: number): number => price * (1 + rate());

/** Return a line. The limits of the shop do not matter here. */
export function line(): string {
  return "-".repeat(width);
}
