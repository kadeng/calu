import { PriceFormatter } from "./pricing";

/** Returns one line of an invoice, with its price in euros. */
export function line(prices: PriceFormatter, item: string, amount: number): string {
  return `${item}: ${prices.format(amount)}`;
}
