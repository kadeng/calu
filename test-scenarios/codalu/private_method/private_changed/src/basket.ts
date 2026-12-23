/** The prices of one order. */
export class Basket {
  #prices: number[] = [];

  /** Adds a price. */
  add(price: number): void {
    this.#prices.push(price);
  }

  /** Returns the sum of the prices, rounded to a whole number. */
  #sum(): number {
    return Math.round(this.#prices.reduce((sum, price) => sum + price, 0));
  }

  /** Returns what the order costs with 19 percent tax. */
  total(): number {
    return this.#sum() * 1.19;
  }

  /** Returns how many prices there are. */
  count(): number {
    return this.#prices.length;
  }
}
