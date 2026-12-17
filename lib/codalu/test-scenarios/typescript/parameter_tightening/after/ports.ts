export interface Flushable {
    /** Flush pending messages. */
    flush(): void
}
export function finish(x: Flushable) { x.flush() }
