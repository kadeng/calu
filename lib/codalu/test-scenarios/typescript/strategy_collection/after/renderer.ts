interface Filter {
    /** Return one filtered row. */
    apply(row:string): string
}
class Trim { apply(row:string) { return row.trim() } }
class Lower { apply(row:string) { return row.toLowerCase() } }
const filters: Filter[] = [new Lower()]
export function pipeline(row:string) {
    for (const step of filters) row = step.apply(row)
    return row
}
