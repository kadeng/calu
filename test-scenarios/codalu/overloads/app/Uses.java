package app;

/** Prints one value of each type. */
class Uses {
    int text(Printer printer) {
        return printer.print("a");
    }

    int number(Printer printer) {
        return printer.print(1);
    }

    int flag(Printer printer) {
        return printer.print(true);
    }
}
