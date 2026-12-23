export function makeKey(): string { return "k"; }

export class Method { [makeKey()](): void {} }
export class Field { [makeKey()] = 1; }
export class Arrow { static [makeKey()] = () => 1; }
export class Shadow {
  get [makeKey()](): number { return 1; }
  makeKey(): void {}
}
export class Auto {
  accessor [makeKey()] = 1;
  makeKey(): void {}
}
export function make(): unknown { return class { [makeKey()](): void {} }; }
