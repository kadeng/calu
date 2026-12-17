export interface Sink { close(): void }
export class Line { close() {} }
export function end(s: Sink) { s.close() }
