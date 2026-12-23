use crate::store::save;


// save is the callee
pub fn export(text: &str, path: &str) { save(text, path) }
pub fn idle() {}
