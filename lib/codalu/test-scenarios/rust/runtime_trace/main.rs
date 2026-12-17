trait Render {
    #[track_caller]
    fn draw(&self);
}
struct Circle;
struct Square;
impl Render for Circle {
    fn draw(&self) {
        println!("Circle.draw {}", std::panic::Location::caller().line());
    }
}
impl Render for Square {
    fn draw(&self) {
        println!("Square.draw {}", std::panic::Location::caller().line());
    }
}
fn direct(c: &Circle) {
    c.draw();
}
fn generic<T: Render>(shape: &T) {
    shape.draw();
}
fn erased(shape: &dyn Render) {
    shape.draw();
}
fn main() {
    direct(&Circle);
    generic(&Circle);
    generic(&Square);
    erased(&Circle);
    erased(&Square);
}
