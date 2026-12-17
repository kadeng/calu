class Shape {
    /** Draw on the selected canvas. */
    draw(): void {}
}
class Square extends Shape { draw(): void {} }
class Circle extends Shape {
    /** Draw in a new window. */
    draw(): void {}
}

function abstract(x: Shape) { x.draw() }
function exact(x: Circle) { x.draw() }
function narrow(x: Shape) { if (x instanceof Circle) x.draw() }
function unchecked(x: any) { x.draw() }
function optional(x: Square | null) { x?.draw() }
function union(x: Circle | Square) { x.draw() }
function callOptional(x: Circle) { x.draw?.() }
function bracket(x: Circle) { x["draw"]() }
function constructed() { new Circle().draw() }
