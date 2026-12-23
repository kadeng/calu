export class T { go(): void {} }
export class Real { go(): void {} }

export interface AsMethod { each<T extends Real>(x: T): T; }
export interface AsProperty { each: <T extends Real>(x: T) => T; }
export interface Unbounded { each<T>(x: T): T; }
export interface NotGeneric { each(x: T): T; }
export type Literal = { each<T extends Real>(x: T): T };

export function method(p: AsMethod, r: Real): void { p.each(r).go(); }
export function property(p: AsProperty, r: Real): void { p.each(r).go(); }
export function unbounded(p: Unbounded, r: Real): void { p.each(r).go(); }
export function notGeneric(p: NotGeneric, r: T): void { p.each(r).go(); }
export function literal(p: Literal, r: Real): void { p.each(r).go(); }
