export interface Sink { write(): void; close(): void }
export function two(first: number, second: number, sink: Sink) {}
export function early(sink: Sink, second: object) {}
export class AfterSpread { write() {} }
export class BeforeSpread { write() {} }
export class TooLate { write() {} }
