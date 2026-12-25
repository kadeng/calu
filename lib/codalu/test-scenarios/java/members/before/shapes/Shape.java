package shapes;

/** Something that can be drawn. */
public interface Shape {
    /** Draws the shape in a size. */
    int draw(int scale);

    /** Draws the shape twice. */
    default int twice() {
        return draw(1) + draw(2);
    }
}
