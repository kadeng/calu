package app;

import app.Door.Surprise;
import app.Door.Trouble;

class Uses {
    /** Marks a use. */
    @interface Mark {
        /** Why. */
        String value() default "";

        /** How often. */
        int times() default 1;
    }

    private Door door;

    int resource() throws Trouble {
        try (Door door = Door.open(); var second = Door.open()) {
            return door.knock() + second.knock();
        }
    }

    void given(Door given) {
        try (given) {
            given.knock();
        }
    }

    String caught() {
        try {
            return "" + Door.open().knock();
        } catch (Trouble trouble) {
            return trouble.explain();
        } catch (Surprise | IllegalStateException both) {
            return both.getMessage();
        } finally {
            door.knock();
        }
    }

    int fieldThenVariable(Other other) {
        door.knock();
        Other door = other;
        return door.knock();
    }

    int branches(Object thing, boolean first) {
        Door chosen = first ? new Door() : (Door) thing;
        if (first) {
            Other door = new Other();
            door.knock();
        } else {
            door.knock();
        }
        do {
            chosen.knock();
        } while (door.knock() > 1);
        return switch (thing) {
            case Door door -> door.knock();
            case Other door -> door.knock();
            default -> 0;
        };
    }

    @Mark("a")
    void marked() { }

    @Mark(value = "a", times = 2)
    void markedTwice() { }
}

class Other {
    int knock() {
        return 2;
    }
}
