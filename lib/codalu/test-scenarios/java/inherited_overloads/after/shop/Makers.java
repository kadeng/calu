package shop;

class Maker {
    First make(String name) { return new First(); }
}

class Middle extends Maker {
}

class Counting extends Middle {
    Second make(int count) { return new Second(); }
    @Override
    Third make(String name) { return new Third(); }
}

interface Source<T> {
    First take(T key);
    First give(T key);
}

abstract class Named implements Source<String> {
    @Override
    public Second2 take(String key) { return new Second2(); }
    public Second2 take(int count) { return new Second2(); }
}

class Second2 extends First {
    @Override
    int run() { return 4; }
}
