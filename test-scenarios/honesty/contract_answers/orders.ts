import { readFileSync } from "node:fs";

export interface Order {
  items: string[];
  age: number;
}

/** Returns a greeting for a customer. */
export function greeting(name: string): string {
  return `Hello, ${name}!`;
}

/** Returns the sum of the prices in cents. */
export function total(prices: number[]): number {
  let result = 0;
  for (const price of prices) {
    result += price;
  }
  return result;
}

/** Reads an order from a JSON file. An order without items gets an empty list. */
export function readOrder(path: string): Order {
  const order = JSON.parse(readFileSync(path, "utf-8"));
  order.items ??= [];
  return order;
}

/** Returns an age in words, for example "12 min". */
export function ageText(seconds: number): string {
  return `${Math.floor(seconds / 60)} min`;
}

/** Returns a line about an order, for example "3 items, 12 min ago". */
export function status(order: Order): string {
  return `${order.items.length} items, ${ageText(order.age)} ago`;
}
