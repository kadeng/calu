package app;

import java.util.function.Supplier;

class Uses {
    Base first = new Base();

    Base second() {
        return new Base(2);
    }

    Base anonymous() {
        return new Base(3) {
            int more() {
                return 1;
            }
        };
    }

    Supplier<Base> reference() {
        return Base::new;
    }

    Object other() {
        return new Unrelated();
    }

    Point point() {
        return new Point(1, 2);
    }

    int accessors(Point point, Sized sized) {
        return point.x() + point.y() + sized.x();
    }

    int parts(Object thing) {
        return switch (thing) {
            case Point(int x, var y) when x > 0 -> x;
            default -> 0;
        };
    }

    Level level(Level given) {
        switch (given) {
            case LOW:
                return Level.HIGH;
            default:
                return Level.valueOf("LOW").next();
        }
    }

    String name(Level given) {
        return switch (given) {
            case LOW -> "low";
            case HIGH -> given.next().title();
        };
    }
}
