mod reexp;
pub struct Inner;
impl Inner { pub fn touch(&self) {} }
pub struct OkVal;
impl OkVal { pub fn report(&self) {} }
pub struct ErrVal;
impl ErrVal { pub fn report(&self) {} }
pub struct Boxed { pub item: Inner }
pub fn use_late_box() {
    let b = Box::new(Inner);
    b.touch();
}
pub struct Box(Inner);
impl Box {
    pub fn new(v: Inner) -> Self { Box(v) }
    pub fn touch(&self) {}
}
pub struct Showable;
impl reexp::Display for Showable {
    fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
pub fn use_err(res: Result<OkVal, ErrVal>) {
    if let Err(e) = res {
        e.report();
    }
}
pub fn use_typed_struct(b: Boxed) {
    let Boxed { item }: Boxed = b;
    item.touch();
}
pub trait Run { fn run(&self); }
impl Run for fn(u32) { fn run(&self) {} }
impl Run for fn(u64) { fn run(&self) {} }

pub fn noop() {}
