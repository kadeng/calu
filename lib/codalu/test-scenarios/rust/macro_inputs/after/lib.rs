fn save() -> bool { false }
macro_rules! persist { () => { save() } }
fn run() {
    assert!(("🍌", save()).1);
    let _ignored = stringify!(save);
    let _literal = format!("failed to save");
    let _emoji_lit = format!("🍌 save");
    let _comment = stringify!(/* save */ local);
    let _prose = "save";
    persist!();
}
