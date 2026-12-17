export interface Drawable {
    draw(): void;
    readonly width: number;
}
export function render(item: any): number {
    item.draw();
    return item.width;
}
export function typedRender(item: Drawable): number {
    item.draw();
    return item.width;
}
