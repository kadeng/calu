export class Cfg {
    static get mode(): string { return "a" }
    static set mode(_v: string) {}
    val: number = 0
}
export function mutate(c: Cfg): void {
    c.val! = 1
}
