package app;

/** Hears about a store. */
@FunctionalInterface
public interface Listener {
    void changed(Store store, int count);

    boolean equals(Object other);
}
