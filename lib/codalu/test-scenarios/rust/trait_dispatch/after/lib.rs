trait Draw {
    /// Draw on the current page.
    fn draw(&self);
}
struct Circle;
impl Draw for Circle { fn draw(&self) { let _page = 1; } }
fn direct(x: &Circle) { x.draw() }
fn object(x: &dyn Draw) { x.draw() }
fn bound<T: Draw>(x: T) { x.draw() }
fn bound_static<T: Draw>(x: T) where T: 'static { x.draw() }
fn opaque(x: impl Draw) { x.draw() }
fn qualified<T>(x: &T) where T: Draw { x.draw() }
