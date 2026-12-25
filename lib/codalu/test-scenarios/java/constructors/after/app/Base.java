package app;

/** A base class with two constructors. */
public class Base {
    private final int size;

    /** Without a size. */
    Base() {
        this(10);
    }

    /** With a size. */
    Base(int size) {
        this.size = size;
    }
}
