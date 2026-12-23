export function user(x: any, makeStore: any, inBlock: any, hoisted: any): void {
  x.makeStore();
  makeStore();
  x.inBlock();
  inBlock();
  x.hoisted();
  hoisted();
}

export function taker(x: any, returned: any, passed: any, stored: any, trace: any): void {
  x.returned();
  returned();
  x.passed();
  passed();
  x.stored();
  stored();
  x.trace();
  trace();
}

export function other(x: any, dump: any): void {
  x.dump();
  dump();
}
