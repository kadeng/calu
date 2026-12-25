package shapes;

/** A round shape. */
public class Circle implements Shape {
    @Override
    public int draw(int scale) {
        return scale * 2 + reset();
    }

    /** Draws in a color. */
    public int draw(int scale, String color) {
        return scale + color.length();
    }

    private int reset() {
        return 0;
    }

    /** Makes a circle. */
    public static Circle create() {
        return new Circle();
    }
}
