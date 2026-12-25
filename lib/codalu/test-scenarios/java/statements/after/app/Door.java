package app;

/** Something that is closed at the end. */
public class Door implements AutoCloseable {
    /** Opens one. */
    static Door open() throws Trouble {
        return new Door();
    }

    /** Knocks. */
    int knock() {
        return 11;
    }

    @Override
    public void close() { }

    /** What can go wrong. */
    static class Trouble extends Exception {
        /** Explains it. */
        String explain() {
            return "a";
        }
    }

    /** What else can go wrong. */
    static class Surprise extends RuntimeException {
        /** Explains it. */
        String explain() {
            return "b";
        }
    }
}
