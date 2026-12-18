/** Say whether a list is empty. */
export function blank(list: { is_empty(): boolean }): boolean {
  return list.is_empty();
}

/** Drain every pipe. */
export function drainAll(pipes: { drain(): void }[]): void {
  for (const pipe of pipes) {
    pipe.drain();
  }
}
