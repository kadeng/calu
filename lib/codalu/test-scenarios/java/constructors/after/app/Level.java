package app;

/** How much. */
enum Level {
    /** Little. */
    LOW(1) {
        @Override
        String title() {
            return "low";
        }
    },
    /** Much. */
    HIGH(2);

    private final int number;

    Level(int number) {
        this.number = number;
    }

    /** The next one. */
    Level next() {
        return HIGH;
    }

    /** The title. */
    String title() {
        return "level";
    }
}
