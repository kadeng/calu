package shop;

class Uses {
    int inherited(Counting maker) { return maker.make("x").run(); }
    int own(Counting maker) { return maker.make(1).run(); }
    int above(Middle maker) { return maker.make("x").run(); }
    int filledIn(Named source) { return source.take("x").run(); }
}
