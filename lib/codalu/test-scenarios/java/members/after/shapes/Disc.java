package shapes;

/** A flat circle. */
public class Disc extends Circle {
    /** Makes a disc. Hides the method of the base class. */
    public static Disc create() {
        return new Disc();
    }

    private int reset() {
        return 1;
    }

    int both() {
        return reset() + draw(1);
    }
}
