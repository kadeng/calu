pub trait A { fn run(&self); }
pub trait Draw { fn draw(&self); }
pub struct Widget;
pub struct Svc;
impl Svc { pub fn run(&self) {} }
pub trait Render { fn render(&self); }
#[derive(Clone)]
pub struct Circle;
impl Render for Circle { fn render(&self) {} }
pub trait Helper { fn help(&self); }
impl<T: Render + Clone> Helper for T { fn help(&self) {} }
