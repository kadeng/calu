export interface Named {
    /** Name. */
    name(): string
}
// do not export
// codalu: implements Named
class Hidden {
    name(): string { return "x" }
}
export function useHidden(h: Hidden): string { return h.name() }
