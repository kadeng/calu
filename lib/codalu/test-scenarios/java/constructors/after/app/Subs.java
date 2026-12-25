package app;

class Silent extends Base { }

class Implicit extends Base {
    Implicit() {
        System.out.println("built");
    }
}

class Explicit extends Base {
    Explicit() {
        super(2);
    }

    Explicit(int size) {
        this();
    }
}

class Unrelated {
    Unrelated() {
        super();
    }
}
