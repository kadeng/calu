export enum Mode { Fast, Slow }
export class Dep { run(): void {} }
export namespace Geom {
    export class Pt { move(): void { return } }
    export function area(p: Pt): void { p.move() }
}
export namespace Geom {
    export function reset(p: Pt): void { p.move() }
}
export namespace Geom.Utils {
    export function scale(p: Geom.Pt): void { p.move() }
}
export class Box {
    dep: Dep = new Dep()
    runner = this.dep
    go(): void { this.runner.run() }
}
export function withThis(this: Box): void { this.dep.run() }
export function useNs(p: Geom.Pt, m: Mode): Mode {
    Geom.area(p)
    Geom.reset(p)
    Geom.Utils.scale(p)
    return Mode.Fast
}
export const Anon = class {
    ping(): void {}
}
export function callAnon(a: InstanceType<typeof Anon>): void { new Anon().ping(); void a }
export default class {
    pong(): void {}
}
