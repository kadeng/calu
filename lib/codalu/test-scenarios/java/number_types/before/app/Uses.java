package app;

class Uses {
    int wide(Printer p, int a, long b) {
        return p.print(a & b) + p.print(a | 0xFFL) + p.print(b ^ a);
    }

    int narrow(Printer p, int a, char c, Integer box) {
        return p.print(a & 1) + p.print(-c) + p.print(-'a') + p.print(~box);
    }

    int signed(Printer p, long b) {
        return p.print(-b) + p.print(-1L);
    }

    int answers(Printer p, boolean a, boolean b) {
        return p.print(a & b);
    }

    int unread(Printer p, Missing missing) {
        return p.print(-missing.value());
    }

    int floats(Printer p, float a, float b) {
        return p.show(a * b) + p.show(-a);
    }

    int texts(Printer p, float a) {
        return p.show("a" + a);
    }
}
