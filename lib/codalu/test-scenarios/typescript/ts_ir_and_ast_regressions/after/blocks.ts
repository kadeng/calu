export class Circle { draw(): void {} }
export class Square { draw(): void {} }
export interface Props { room: Circle }
export function testScopes(flag: boolean, props: Props): void {
    const t = new Circle()
    if (flag) {
        let t = new Square()
        t.draw()
    }
    t.draw()
    const { room }: { room: Circle } = props
    room.draw()
}
