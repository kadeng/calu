/** The limits of the shop. No order may exceed them. */
import { low as rate } from "./tax";

export const limits = {
  // Single pieces.
  items: 20,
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
