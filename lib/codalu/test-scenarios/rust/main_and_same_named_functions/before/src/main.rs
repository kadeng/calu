mod local;
mod remote;
fn backup() { crate::remote::save(); }
fn main() { local::save(); backup(); }
