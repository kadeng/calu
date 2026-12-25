package app;

import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;

class Uses {
    private final Consumer<Store> field = store -> store.save();

    void listen(Listener listener) { }

    void each(Consumer<? super Store> consumer) { }

    int count(Function<Store, Integer> counter) {
        return 0;
    }

    void ownInterface() {
        listen((store, count) -> store.save());
        Listener listener = (store, count) -> {
            store.save();
        };
    }

    void libraryInterface() {
        each(store -> store.save());
        count(store -> store.save());
        Comparator<Store> order = (a, b) -> a.save() - b.save();
    }

    Consumer<Store> returned() {
        return store -> store.save();
    }

    void streams(List<Store> stores, Map<String, Store> byName) {
        stores.forEach(store -> store.save());
        stores.stream().filter(s -> s.save() > 0).map(s -> s.next()).forEach(s -> s.save());
        stores.stream().map(Store::name).forEach(name -> name.trim());
        byName.forEach((name, store) -> store.save());
        byName.values().stream().findFirst().get().save();
    }

    int results(Optional<Store> found, Supplier<Store> supplier) {
        return found.map(store -> { return store.next(); }).orElseThrow().save();
    }

    void references(List<Store> stores, Store store) {
        stores.forEach(Store::save);
        count(Store::save);
        Supplier<Integer> own = store::save;
        Supplier<Store> made = Store::new;
    }

    void text(List<String> save) {
        save.forEach(store -> store.length());
    }

    void unclear(Missing missing) {
        missing.with(store -> store.save());
    }
}
