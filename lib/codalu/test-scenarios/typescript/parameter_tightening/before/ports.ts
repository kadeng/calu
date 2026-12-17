export interface Flushable {
    /** Flush pending messages. */
    flush(): void
}
export function finish(x: any) { x.flush() }
