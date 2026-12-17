import { memo } from "./react"
import { Row } from "./row"
export const Cached = memo(Row)
export function List() { return <Cached /> }
