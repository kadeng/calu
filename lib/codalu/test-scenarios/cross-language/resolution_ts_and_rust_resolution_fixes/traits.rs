pub trait TraitA { fn run(&self); }
pub trait TraitB { fn run(&self); }
pub struct Worker;
impl Worker { pub fn run(&self) {} }
impl TraitA for Worker { fn run(&self) {} }
impl TraitB for Worker { fn run(&self) {} }
pub fn use_all(a: &dyn TraitA, b: &dyn TraitB, w: &Worker) {
    a.run();
    b.run();
    w.run();
    TraitA::run(w);
    Worker::run(w);
}
pub trait Render { fn render(&self); }
pub struct Node;
impl Render for Node { fn render(&self) {} }
pub fn render_sync<T: Render + Send + Sync>(x: &T) { x.render(); }
pub fn via_alias(a: crate::types::Active) { a.touch(); }
pub struct Target;
impl Target { pub fn hit(&self) {} }
async fn get_res() -> Result<Target, ()> { Err(()) }
fn get_opt() -> Option<Target> { None }
pub async fn use_res() -> Result<(), ()> {
    get_res().await?.hit();
    get_opt().unwrap().hit();
    get_opt().expect("missing").hit();
    Ok(())
}
