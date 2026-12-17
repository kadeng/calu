use serde::ser::Serialize;
use serde::de::Deserialize;
use std::fmt as fmt_alias;
mod re { pub use std::fmt::Display; }
mod custom {
    pub trait Display {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result;
    }
}
struct AllocStr;
impl alloc::string::ToString for AllocStr {
    fn to_string(&self) -> String { String::from("a") }
}
struct SerVal;
impl Serialize for SerVal { fn serialize(&self) {} }
struct DeVal;
impl Deserialize for DeVal { fn deserialize() {} }
struct Reexp;
impl re::Display for Reexp {
    fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
struct AliasFmt;
impl fmt_alias::Display for AliasFmt {
    fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
}
mod glob_ok {
    use std::fmt::*;
    pub struct GlobFmt;
    impl Display for GlobFmt {
        fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
    }
}
mod glob_mixed {
    use super::custom::*;
    use std::fmt::*;
    pub struct MixedFmt;
    impl Display for MixedFmt {
        fn fmt(&self, _f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { Ok(()) }
    }
}

