import { finish } from "./ports"
import { Buffer } from "./devices"
export function release(b: Buffer) { finish(b) }
