package uses;

import java.util.List;
import java.util.Map;
import java.util.function.IntUnaryOperator;
import shapes.Circle;
import shapes.Cube;
import shapes.Disc;
import shapes.Label;
import shapes.Shape;

class Uses {
    private final Circle field = Circle.create();
    static final Shape SHARED = new Shape() {
        @Override
        public int draw(int scale) {
            return 4;
        }
    };

    int onClass(Circle circle) {
        return circle.draw(1);
    }

    int onField() {
        return this.field.draw(1) + field.draw(2);
    }

    int onSubclass(Disc disc) {
        return disc.draw(1);
    }

    int onContract(Shape shape) {
        return shape.draw(1);
    }

    int onItems(List<? extends Shape> shapes, Map<String, Circle> byName, Circle[] circles) {
        int sum = 0;
        for (Shape shape : shapes) {
            sum += shape.draw(1);
        }
        for (var entry : byName.entrySet()) {
            sum += entry.getValue().draw(1);
        }
        return sum + circles[0].draw(1) + byName.get("a").draw(2);
    }

    <T extends Shape> int onBounded(T shape) {
        return shape.draw(1);
    }

    int onOther(Label label, Cube cube) {
        return label.draw(1) + cube.draw(1);
    }

    int withColor(Circle circle) {
        return circle.draw(1, "red");
    }

    int onLibrary(IntUnaryOperator draw, Canvas canvas) {
        return draw.applyAsInt(1) + canvas.draw(1);
    }

    int onChecked(Object thing) {
        if (thing instanceof Circle circle && circle.draw(1) > 0) {
            return circle.draw(2);
        }
        if (!(thing instanceof Label circle)) {
            return ((Cube) thing).draw(1);
        }
        return circle.draw(3);
    }

    Circle made() {
        return Circle.create();
    }

    Disc madeDisc() {
        return Disc.create();
    }
}
