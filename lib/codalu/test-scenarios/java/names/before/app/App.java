package app;

import static tools.Tools.SETTING;
import static tools.Tools.check;
import static tools.Tools.save;

import base.Base;

class App extends Base {
    int inherited() {
        return save("a");
    }

    int byThis() {
        return this.save("a") + super.save("b");
    }

    int ofTheClass() {
        return Base.store("a") + App.store("b") + store("c");
    }

    int nestedClasses() {
        return new Setting().run() + new Part() { }.hashCode();
    }

    int imported() {
        return check("a") + SETTING.run();
    }

    int qualified() {
        return tools.Tools.save("a");
    }

    static class Nested {
        int save;

        int throughTheClassAround(App app) {
            return app.save("a") + store("b");
        }
    }

    class Inner {
        int check;

        int ofTheObjectAround() {
            return save("a") + App.this.save("b") + check("c");
        }

        Runnable later(Runnable check) {
            check.run();
            return () -> check("d");
        }
    }
}
