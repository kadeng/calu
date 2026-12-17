mod model;
mod gw;
mod a;
mod io;
mod bg;
mod store;
mod aliases;
use model::{A, Circle, Draw, Helper, Render, Svc, Widget};
fn flush() {}
fn call_widget(w: &Widget, d: &dyn Draw) { w.draw(); d.draw(); }
fn call_blanket(c: &Circle, h: &dyn Helper) { c.help(); h.help(); }
fn call_svc(s: &Svc, a: &dyn A) { s.run(); a.run(); }
fn call_alias(x: crate::aliases::Active) { x.touch(); }
