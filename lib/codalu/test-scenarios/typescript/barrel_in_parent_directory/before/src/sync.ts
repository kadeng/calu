import { flush as commit } from "../lib/index.js"
export function sync() { return commit() }
