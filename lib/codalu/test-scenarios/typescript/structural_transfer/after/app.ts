interface Drawable {
    /** Draw on the current canvas. */
    draw(): void
}
interface Colored extends Drawable { color(): string }
class Ball { draw() {} color() { return "red" } }
class Blue extends Ball { draw() {} }
class Other { draw() {} }
function render(x: Drawable) { x.draw() }
function relay(y: Colored) { render(y) }
function run() { relay(new Ball()) }
