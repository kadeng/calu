class Local { open(): void {} }
class Remote { open(): void { return } }
function shortFn(): void {}
function longFn(): void {}
export function inCallback(items: number[]): void {
    let t = new Local()
    items.forEach(() => { t = new Remote() })
    t.open()
}
export function inForOf(items: number[]): void {
    let t = new Local()
    for (const _ of items) { t = new Remote() }
    t.open()
}
export function innerShadow(items: number[]): void {
    let t = new Local()
    items.forEach(() => { let t = new Remote(); return t })
    t.open()
}
export let active = new Local()
export function swapActive(): void { active = new Remote() }
export function readActive(): void { active.open() }
export let calc = shortFn
export function swapCalc(): void { calc = longFn }
export function runCalc(): void { calc() }
