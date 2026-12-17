export type Drawable = {
    /** Draw onto a canvas. */
    draw: (canvas: string[]) => void;
    readonly width: number;
    label?: string;
}
export type ColoredDrawable = Drawable & {
    color(): string;
}
export class Card {
    width: number = 10;
    draw(canvas: string[], extra: number): void {}
}
export class PaintedCard {
    get width(): number { return 5 }
    draw(canvas: string[]): void {}
    color(): string { return "red" }
}
export class BrokenCard {
    draw(canvas: string[]): void {}
}
export function render(d: Drawable): void { d.draw([]) }
export function renderColored(d: ColoredDrawable): void { d.draw([]) }
