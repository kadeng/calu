package app;

import java.lang.reflect.Array;

/** Prints values of every type. */
public class Printer {
    /** Prints a text. */
    int print(String text) {
        return 1;
    }

    /** Prints a number. */
    int print(int number) {
        return 22;
    }

    /** Prints a big number. */
    int print(long number) {
        return 3;
    }

    /** Prints anything. */
    int print(Object thing) {
        return 4;
    }

    /** Prints a row. */
    int print(int[] row) {
        return Array.getLength(row);
    }

    /** Prints with arguments. */
    int print(String text, Object... values) {
        return values.length;
    }

    /** Prints a small number. */
    int print(float number) {
        return 7;
    }

    /** Has the name that Kotlin gives to Object. */
    static class Any { }
}
