package app;

/** Something with an x. */
interface Sized {
    int x();
}

/** A place. */
record Point(int x, int y) implements Sized {
    Point {
        if (x < 0) {
            throw new IllegalArgumentException();
        }
    }

    public int y() {
        return y;
    }
}
