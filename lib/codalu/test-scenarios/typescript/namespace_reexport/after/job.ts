import * as formats from "./formats.js"
export function read(row:string) { return formats.csv.parse(row) }
