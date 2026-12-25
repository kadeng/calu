package uses;

import static shop.ShelfKt.count;

import java.util.List;
import shop.Shelf;
import shop.ShelfKt;

class FromJava extends Shelf {
    FromJava() {
        super(2);
    }

    @Override
    public int fill(int count) {
        return count + 1;
    }

    int members(Shelf shelf) {
        shelf.setLabel("b");
        return shelf.fill(1) + shelf.getLabel().length();
    }

    int ofTheFile(List<Shelf> shelves) {
        return ShelfKt.count(shelves) + count(shelves);
    }

    String extension(Shelf shelf) {
        return ShelfKt.describe(shelf, "a");
    }

    Shelf built() {
        return Shelf.build();
    }

    Shelf companion() {
        return Shelf.Companion.build();
    }

    int unrelated(List<String> shelves) {
        return shelves.size();
    }
}
