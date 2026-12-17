trait Render { fn render(&self); }
trait Helper { fn help(&self); }
struct Circle;
struct Plain;
impl Render for Circle { fn render(&self) {} }
impl Plain { fn help(&self) {} }
impl<T: Render> Helper for T { fn help(&self) { return; } }
fn use_circle(c: &Circle) { c.help(); }
fn use_plain(p: &Plain) { p.help(); }
fn use_helper(h: &dyn Helper) { h.help(); }
