function run(): void {}
export { run } from "./other"
export function callLocal(): void { run() }
