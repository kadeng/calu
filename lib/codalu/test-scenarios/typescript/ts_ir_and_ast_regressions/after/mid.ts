function run(): number { return 2 }
export { run } from "./other"
export function localCall(): number { return run() }
