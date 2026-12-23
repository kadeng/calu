pub trait Render {
    fn render(&self);
}
pub trait Draw {
    fn draw(&self);
}
pub struct Circle;
pub struct Plain;
impl Render for Circle {
    fn render(&self) {}
}
impl Plain {
    fn draw(&self) {}
}
impl<T: ?Sized + Render> Draw for T {
    fn draw(&self) { self.render(); }
}
pub fn use_circle(circle: &Circle) {
    circle.draw();
}
pub fn use_plain(plain: &Plain) {
    plain.draw();
}
