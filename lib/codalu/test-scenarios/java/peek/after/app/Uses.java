package app;

import java.util.Deque;
import java.util.List;
import java.util.PriorityQueue;
import java.util.Queue;
import java.util.Stack;
import java.util.stream.Stream;

class Uses {
    int queue(Queue<Store> stores) {
        return stores.peek().save();
    }

    int deque(Deque<Store> stores) {
        var next = stores.peek();
        return next.save();
    }

    int others(Stack<Store> stack, PriorityQueue<Store> sorted) {
        return stack.peek().save() + sorted.peek().save();
    }

    void stream(List<Store> stores, Stream<Store> stream) {
        stores.stream().peek(store -> store.save()).forEach(store -> store.save());
        stream.peek(store -> { }).forEach(store -> store.save());
    }

    int text(Queue<String> save) {
        return save.peek().length();
    }
}
