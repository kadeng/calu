use std::ops::Deref;

trait Render {
    #[track_caller]
    fn draw(&self);
}
struct Circle;
struct Square;
struct Wrapper(Circle);

impl Deref for Wrapper {
    type Target = Circle;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}
impl Circle {
    #[track_caller]
    fn new() -> Self {
        println!("Circle.new {}", std::panic::Location::caller().line());
        Circle
    }
    #[track_caller]
    fn radius(&self) -> u32 {
        println!("Circle.radius {}", std::panic::Location::caller().line());
        1
    }
}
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
    let _ = c.radius();
}
fn generic<T: Render>(shape: &T) {
    shape.draw();
}
fn where_bound<T>(shape: &T)
where
    T: Render,
{
    shape.draw();
}
fn erased(shape: &dyn Render) {
    shape.draw();
}
fn boxed(shape: Box<dyn Render>) {
    shape.draw();
}
fn via_ufcs(c: &Circle) {
    Render::draw(c);
}
fn via_option(opt: Option<&Circle>) {
    if let Some(c) = opt {
        c.draw();
    }
}
fn via_slice(items: &[Circle]) {
    for c in items {
        c.draw();
    }
}
fn via_deref(w: &Wrapper) {
    w.draw();
}
fn via_closure(c: &Circle) {
    let f = |x: &Circle| {
        x.draw();
    };
    f(c);
}
fn main() {
    let c = Circle::new();
    direct(&c);
    generic(&c);
    generic(&Square);
    where_bound(&c);
    erased(&c);
    erased(&Square);
    boxed(Box::new(Circle));
    via_ufcs(&c);
    via_option(Some(&c));
    via_slice(&[Circle]);
    via_deref(&Wrapper(Circle));
    via_closure(&c);
}
