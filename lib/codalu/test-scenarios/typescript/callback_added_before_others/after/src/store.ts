export const makeStore = (count: number) => ({ count });

export function totals(rows: number[]): number[] {
  if (rows.some((row) => row < 0)) {
    const refuse = () => new Error("negative");
    throw refuse();
  }
  return rows.map((row) => {
    const twice = () => row * 2;
    return twice();
  });
}

export function average(rows: number[]): number {
  if (rows.length > 0) {
    const sum = () => rows.reduce((a, b) => a + b);
    return sum() / rows.length;
  }
  return 0;
}
