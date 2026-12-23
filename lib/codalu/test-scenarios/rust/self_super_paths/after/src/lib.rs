pub mod nested;
pub mod store {
    pub fn save() -> i32 { 2 }
}
pub mod inline {
    use self::super::store::save as keep;
    pub mod store {
        pub fn save() -> i32 { 3 }
    }
    pub fn direct() -> i32 { self::super::store::save() }
    pub fn renamed() -> i32 { keep() }
    pub fn own() -> i32 { self::store::save() }
}
