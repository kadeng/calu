export interface Drawable { draw(): void }
// codalu: implements Drawable
export class Banner {
    renderSelf(): void {}
}
export class Badge { // codalu: implements Drawable
    draw(): void {}
}
/*
 * codalu: implements Drawable
 */
export class Ribbon {
    draw(): void {}
}
export function render(d: Drawable): void { d.draw() }
