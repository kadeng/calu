package shapes

interface Shape {
    /** Draw the shape once. */
    fun draw(scale: Int): Int

    fun name() = "shape"
}

abstract class Solid : Shape {
    abstract fun volume(): Int
}

class Circle : Shape {
    override fun draw(scale: Int) = scale * 2

    fun draw(scale: Int, color: String) = scale + color.length
}

class Cube : Solid(), Shape {
    override fun draw(scale: Int) = 6 * scale
    override fun volume() = 1
}

interface Named {
    fun name(): String
}

class Label : Named {
    override fun name() = "label"
    fun draw(scale: Int) = 0
}
