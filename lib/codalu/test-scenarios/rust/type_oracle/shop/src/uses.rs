//! Uses of common names.
use crate::store::run as start; // "renamed import"
use crate::store::{Database, Field, Meadow, Scale, Shape, Square, Stage};
use parts::Part;
use remotelib::{Draw, connect};
use std::collections::BTreeMap;

macro_rules! first {
    ($e:expr) => {
        $e
    };
}

fn both() -> (Database, BTreeMap<&'static str, usize>) {
    (Database::new("both"), BTreeMap::new())
}

/// Look things up.
pub fn lookups() {
    let (main, seen) = both();
    seen.get("library map");
    connect().get("library type");
    main.get("the type");
    first!(main.get("in a macro"));
    first!(seen.get("library map in a macro"));
    both()
        // get
        .0
        .get("over several lines");
}

/// Read places.
pub fn places() {
    let all: Vec<_> = vec![both().0];
    let _ = all[0].path.len() + "field".len();
    let _ = all[0].path().len() + "method".len();
}

/// Measure things.
pub fn areas(any: &dyn Shape, fields: &[Box<dyn Field>], generic: impl Shape) {
    let all = (Square, Meadow);
    all.0.area("the implementation");
    all.1.area("another trait");
    any.area("trait object");
    generic.area("type parameter");
    fields[0].area("object of another trait");
}

/// Weigh things.
pub fn weights(any: &dyn Part) {
    let all = (Square, Meadow);
    all.0.weigh("implementation of another package's trait");
    all.1.weigh("another trait of the project");
    any.weigh("object of another package's trait");
}

/// Draw things.
pub fn drawings(any: &[&dyn Draw]) {
    let all = (Square, Meadow);
    all.0.draw("library trait");
    all.1.draw("no trait");
    any[0].draw("library trait object");
}

/// Use functions as values.
pub fn functions(run: usize, later: fn()) {
    let _ = run + "number".len();
    start();
    let run = later;
    run(); // "function pointer"
}

/// Name a variant.
pub fn stages(stage: &Stage) -> bool {
    let closed = Stage::Closed("variant".into());
    matches!(stage, Stage::Open) || matches!(closed, Stage::Open) // "variant in a macro"
}
