package app;

import java.util.List;

class Uses {
    private String name;

    int text(Printer p) {
        return p.print("a") + p.print(name) + p.print("n" + 1) + p.print(name.trim());
    }

    int number(Printer p, List<String> names) {
        return p.print(1) + p.print(names.size());
    }

    int big(Printer p) {
        return p.print(1L);
    }

    int thing(Printer p, List<String> names) {
        return p.print(names) + p.print(this) + p.print(1.5) + p.print(Uses.class);
    }

    int small(Printer p) {
        return p.print(1.5f);
    }

    /** Has the name of a class of the library. */
    static class Class { }

    int row(Printer p) {
        return p.print(new int[] {1, 2});
    }

    int values(Printer p) {
        return p.print("a", 1) + p.print("a", 1, 2);
    }

    int unclear(Printer p, Missing missing) {
        return p.print(missing.value());
    }

    <T extends Uses> T find() {
        return null;
    }

    int bounded(Printer p) {
        return p.print(find());
    }
}
