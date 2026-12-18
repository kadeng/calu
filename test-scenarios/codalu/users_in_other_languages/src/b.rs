use crate::c::print_something_c;

/// Print "Hello World" by calling `print_something_c`.
pub fn print_something_b() {
    print_something_c();
}

/// Does not use it.
pub fn idle() {}

struct Greeter;

impl Greeter {
    /// Greets.
    fn greet(&self) {
        print_something_c();
    }
}
