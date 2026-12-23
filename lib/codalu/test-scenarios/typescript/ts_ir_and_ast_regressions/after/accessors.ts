export class Cfg {
    static get mode(): string { return "a" }
    static set mode(_v: string) {}
    val: number = 0
    get level(): number { return 0 }
    set level(_v: number) {}
}
export function mutate(c: Cfg): void {
    c.val! = 1
    c.level! = 1
}
