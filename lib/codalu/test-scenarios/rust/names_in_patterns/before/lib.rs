mod model;
mod prelude;
use model::{Other, Point, Status, Unit};
use prelude::State;

fn by_match(s: Status) -> u32 {
    match s {
        Status::Active => 0,
        Status::Done(n) | Status::Failed { code: n } => n,
    }
}
fn by_alias(s: State) -> bool { if let State::Active = s { true } else { false } }
fn by_else(s: Status) -> u32 { let crate::model::Status::Done(n) = s else { return 0 }; n }
fn by_loop(all: Vec<Option<Status>>) { for one in all { while let Some(Status::Active) = one {} } }
fn by_glob(s: Status) -> bool {
    use crate::model::Status::*;
    match s { Active => true, _ => false }
}
fn by_other(o: Other) -> u32 { match o { Other::Active => 0, Other::Done(n) => n } }
fn by_parameter(Point { x }: Point) -> u32 { x }
fn by_closure() -> u32 { let f = |Point { x }: Point| x; f(Point { x: 1 }) }
fn by_variable(point: Point) -> u32 { let unit = point; unit.x }
fn by_bare_name(u: Unit) { let Unit = u; }
