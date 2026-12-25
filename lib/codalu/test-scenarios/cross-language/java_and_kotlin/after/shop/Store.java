package shop;

import java.util.function.Consumer;

/** A store written in Java. */
public class Store {
    private String title = "a";

    /** Saves. */
    public int save(String name) {
        return name.length() + 1;
    }

    /** The title. */
    public String getTitle() {
        return title;
    }

    /** Changes the title. */
    public void setTitle(String title) {
        this.title = title;
    }

    /** Opens a store. */
    public static Store open() {
        return new Store();
    }

    /** Hands the store out. */
    public void lend(Consumer<Store> to) {
        to.accept(this);
    }
}
