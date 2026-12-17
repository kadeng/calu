export class Circle { draw(): void {} }
export class Service {
    #secret(): void {}
    run(): void { this.#secret() }
}
export class Box<T> { val: T; constructor(v: T) { this.val = v } }
export function makeBox<T>(v: T): Box<T> { return new Box<T>(v) }
export function takeMap(
    m: Map<string, Circle>,
    rm: ReadonlyMap<string, Circle>,
    ro: Readonly<Circle>,
    nn: NonNullable<Circle | null>,
    aw: Awaited<Promise<Circle>>,
) {
    m.get('k').draw();
    rm.get('k').draw();
    ro.draw();
    nn.draw();
    aw.draw();
    new Box<Circle>(nn);
    makeBox<Circle>(nn);
}
