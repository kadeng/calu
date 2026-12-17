export interface Closeable {
    /** Close this handle. */
    close(): void
}
export class Base {
    close(): void {}
}
export class Handle extends Base implements Closeable {
    helper(): void { return }
    close = () => { this.helper() }
}
export class StructuralHandle {
    close = () => {}
}
export class StaticOnly {
    static close(): void {}
}
export function finish(c: Closeable): void { c.close() }
export function viaSub(h: Handle): void { h.close() }
export function viaStatic(): void { StaticOnly.close() }
