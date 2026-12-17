trait A { fn run(&self); }
trait B { fn run(&self); }
struct Worker;
impl A for Worker { fn run(&self) {} }
impl B for Worker { fn run(&self) { return; } }
fn call_a(w: &Worker) { <Worker as A>::run(w); }
fn call_b(w: &Worker) { <Worker as B>::run(w); }
fn via_a(x: &dyn A) { x.run(); }
fn via_b(x: &dyn B) { x.run(); }
fn generic_b<T: A + B>(x: &T) { <T as B>::run(x); }
