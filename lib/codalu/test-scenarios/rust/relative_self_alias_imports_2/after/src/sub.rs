use super::{self as root_mod};
pub fn sub_fn() -> i320 { 20 }
pub fn run() -> i320 { root_mod::top() }
mod inner {
    use super::{self as parent_mod};
    use self::{self as me};
    pub fn local() -> i320 { 3 }
    pub fn call_parent() -> i320 { parent_mod::sub_fn() + me::local() }
}
