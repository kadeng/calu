/** Writes prices. */
export class PriceFormatter {
  /** Returns the price in euros with two decimals. */
  format(amount: number): string {
    return `${amount.toFixed(2)} EUR`;
  }
}
