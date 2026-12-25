package uses

import shapes.Circle
import shapes.Cube
import shapes.Label
import shapes.Named
import shapes.Shape

fun direct(circle: Circle) = circle.draw(1)

fun created() = Circle().draw(1)

fun nullable(circle: Circle?) = circle?.draw(1) ?: circle!!.draw(2)

fun byContract(shape: Shape) = shape.draw(1)

fun manyByContract(shapes: List<Shape>) = shapes.map { it.draw(1) }

fun <T : Shape> bounded(shape: T) = shape.draw(1)

fun unrelated(label: Label) = label.draw(1)

fun otherShape(cube: Cube) = cube.draw(1)

fun twoArguments(circle: Circle) = circle.draw(1, "red")

fun checked(shape: Shape) = if (shape is Circle) shape.draw(1) else 0

fun chosen(shape: Shape) = when (shape) {
    is Circle -> shape.draw(1)
    else -> shape.draw(2)
}

fun cast(shape: Any) = (shape as Circle).draw(1)

fun checkedInterface(shape: Shape) = if (shape is Named) shape.name() else ""

fun untyped(shape: dynamic) = shape.draw(1)
