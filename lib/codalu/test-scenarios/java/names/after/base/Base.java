package base;

/** A base class with members of every kind. */
public abstract class Base implements Defaults {
    protected int save;

    /** Saves. */
    protected int save(String name) {
        return name.length() + 1;
    }

    /** Saves under a fixed name. */
    public static int store(String name) {
        return 1;
    }

    /** A class that subclasses see by its bare name. */
    protected static class Part {
        int run() {
            return 1;
        }
    }
}
