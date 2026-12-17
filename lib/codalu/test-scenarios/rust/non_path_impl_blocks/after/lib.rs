trait Draw { fn draw(&self); }
struct Circle;
struct Square;
struct Wrapper<T> { inner: T }
impl Draw for &Circle { fn draw(&self) { return; } }
impl Draw for Box<Square> { fn draw(&self) {} }
impl<T: Draw> Wrapper<T> {
    fn show(&self) { self.inner.draw(); }
}
fn direct_circle(c: &Circle) { c.draw(); }
fn direct_square(s: Box<Square>) { s.draw(); }
fn via_trait(d: &dyn Draw) { d.draw(); }
