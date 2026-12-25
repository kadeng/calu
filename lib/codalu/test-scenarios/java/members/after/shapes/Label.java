package shapes;

/** Not a shape. */
public final class Label implements Comparable<Label> {
    public int draw(int scale) {
        return 3;
    }

    @Override
    public int compareTo(Label other) {
        return 0;
    }
}
