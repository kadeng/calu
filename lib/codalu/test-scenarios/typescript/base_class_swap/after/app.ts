import { Draft } from "./view"
export function commit(d: Draft) { return d.save() }
