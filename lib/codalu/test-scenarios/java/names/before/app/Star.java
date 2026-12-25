package app;

import static tools.Tools.*;

class Star {
    int opened() {
        return save("a") + SETTING.run();
    }

    int own(String check) {
        return check(1) + check.length();
    }

    private int check(int number) {
        return number;
    }
}
