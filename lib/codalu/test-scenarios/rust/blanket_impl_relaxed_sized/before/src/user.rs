use crate::traits::{Label, Stamp, Twin};
#[derive(Clone)]
pub struct Item;
pub struct Own;
impl Own {
    pub fn label(&self) {}
}
pub fn label(item: &Item) {
    item.label();
}
pub fn own_label(own: &Own) {
    own.label();
}
pub fn note(item: &Item) {
    item.note();
}
pub fn stamp(item: &Item) {
    item.stamp();
}
pub fn twin(item: &Item) {
    item.twin();
}
