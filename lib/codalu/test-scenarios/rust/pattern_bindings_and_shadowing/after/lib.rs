struct Item;
struct Other;
struct Boxed { x: Item }
struct Wrap(Item);
impl Item { fn bar(&self) -> u32 { 10 } }
impl Other { fn bar(&self) -> u32 { 2 } }
fn typed_opt() -> Option<Item> { Some(Item) }
fn use_if_let(x: &Other, opt: Option<Item>) {
    if let Some(x) = opt { x.bar(); }
    x.bar();
}
fn use_if_let_shadow(x: Option<Item>) {
    if let Some(x) = x { x.bar(); }
}
fn use_while_let(x: &Other, opt: Option<Item>) {
    while let Some(x) = opt { x.bar(); break; }
}
fn use_match(x: &Other, opt: Option<Item>) {
    match opt {
        Some(x) => { x.bar(); }
        None => { x.bar(); }
    }
}
fn use_let_else(x: &Other, opt: Option<Item>) {
    let Some(x) = opt else { return; };
    x.bar();
}
fn use_struct_pat(x: &Other, b: Boxed) {
    let Boxed { x } = b;
    x.bar();
}
fn use_tuple_struct_pat(x: &Other, w: Wrap) {
    let Wrap(x) = w;
    x.bar();
}
fn use_slice_pat(x: &Other, arr: &[Item]) {
    let [x, ..] = arr else { return; };
    x.bar();
}
fn use_closure_pat(opt: Option<Wrap>, b_opt: Option<Boxed>) {
    let _ = opt.map(|Wrap(x)| x.bar());
    let _ = b_opt.map(|Boxed { x }| x.bar());
}
fn use_typed_call_shadow(x: &Other) {
    if let Some(x) = typed_opt() { x.bar(); }
}
fn use_unknown_shadow(x: &Other) {
    if let Some(x) = std::env::var("X").ok() { x.bar(); }
}
fn use_tuple_param((a, b): (Item, Other)) {
    a.bar();
    b.bar();
}
