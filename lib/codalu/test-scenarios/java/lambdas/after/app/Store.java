package app;

/** Something that is saved. */
public class Store {
    /** Saves. */
    public int save() {
        return 11;
    }

    /** The name. */
    public String name() {
        return "a";
    }

    /** Another store. */
    public Store next() {
        return this;
    }
}
