/** Returns the sum of the rows. */
export function sum(rows: number[]): number {
  return rows.reduce((a, b) => a + b, 0);
}

/** Returns the average of the rows. */
export function average(rows: number[]): number {
  return sum(rows) / rows.length;
}
