mod model;
mod a;
mod b;
use model::{A, B, Worker};
fn call_a(w: &Worker) { <Worker as A>::run(w); }
fn call_b(w: &Worker) { <Worker as B>::run(w); }
fn via_a(x: &dyn A) { x.run(); }
fn via_b(x: &dyn B) { x.run(); }
fn generic_b<T: A + B>(x: &T) { <T as B>::run(x); }
