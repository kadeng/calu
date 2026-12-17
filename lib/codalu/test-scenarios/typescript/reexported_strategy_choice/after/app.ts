import { Store } from "./provider"
interface Writer {
    /** Persist the message. */
    write(): number
}
function flush(out: Writer) { return out.write() }
export function backup() { return flush(new Store()) }
