mod store;
use std::sync::Arc;
use store::C_ITEM;
pub struct Item;
pub struct Gen<T>(T);
impl Item {
    pub fn new() -> Self { Item }
    pub fn bar(&self) -> u32 { 1 }
    pub fn convert<T>(&self) -> Item { Item }
}
impl<T> Gen<T> {
    pub fn new(_v: T) -> Self { unreachable!() }
    pub fn bar(&self) -> u32 { 10 }
}
fn make<T>() -> Item { Item }
const LOCAL_C: Item = Item;
static LOCAL_S: Item = Item;
mod sub {
    pub fn call_super() -> u32 { super::Item::new().bar() }
}
fn turbofish(x: &Item) -> u32 { make::<u32>().bar() + x.convert::<u32>().bar() }
fn deref_call(x: &Item) -> u32 { (*x).bar() }
fn arc_call() -> u32 { let x = Arc::new(Item); x.bar() }
fn global_calls() -> u32 { LOCAL_C.bar() + LOCAL_S.bar() + C_ITEM.bar() }
fn gen_turbofish() -> u32 { let g = Gen::<u32>::new(1); g.bar() }
