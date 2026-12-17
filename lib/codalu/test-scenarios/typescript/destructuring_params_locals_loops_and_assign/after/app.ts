import * as ns from "./ns"
export interface Closeable {
    /** Close resource. */
    close(): void
}
export class File implements Closeable {
    close(): void { return }
}
export class Other {
    close(): void {}
}
export function viaParam({ close }: Closeable): void { close() }
export function viaRenamed({ close: shut }: File): void { shut() }
export function viaLocal(f: File): void {
    const { close } = f
    close()
}
export function viaLoop(files: File[]): void {
    for (const { close } of files) close()
}
export function viaArray(pair: [File, Other]): void {
    const [first] = pair
    first.close()
}
export function viaAssign(f: File): void {
    let close = () => {}
    ({ close } = f)
    close()
}
export function viaNs(): void {
    const { save: s } = ns
    s()
}
export function negative({ close }: Other): void { close() }
