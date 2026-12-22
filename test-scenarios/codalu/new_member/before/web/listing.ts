/** Return the paths of some things, joined by commas. */
export function joined(things: any[]): string {
  return things.map((thing) => thing.path).join(", ");
}

/** Say which path a request opens. */
export function opened(request: any): string {
  return `open ${request.path}`;
}

/** Return the length of the longest path. */
export function longest(things: any[]): number {
  return Math.max(...things.map((thing) => thing.path.length));
}
