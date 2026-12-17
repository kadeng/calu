use super::{self as root_mod};
pub fn sub_fn() -> i32 { 2 }
pub fn run() -> i32 { root_mod::top() }
mod inner {
    use super::{self as parent_mod};
    use self::{self as me};
    pub fn local() -> i32 { 3 }
    pub fn call_parent() -> i32 { parent_mod::sub_fn() + me::local() }
}
