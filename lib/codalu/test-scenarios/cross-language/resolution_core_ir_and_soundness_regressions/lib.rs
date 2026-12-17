pub trait Draw { fn draw(&self); }
pub trait SubDraw: Draw { fn draw(&self); }
pub trait Extra {}
pub struct A;
pub struct B;
impl Draw for A { fn draw(&self) {} }
impl Draw for B { fn draw(&self) {} }
impl SubDraw for B { fn draw(&self) {} }
impl Extra for A {}
pub fn use_dyn(x: &(dyn Draw + Extra)) { x.draw(); }
pub fn use_sub(x: &dyn SubDraw) { x.draw(); }
