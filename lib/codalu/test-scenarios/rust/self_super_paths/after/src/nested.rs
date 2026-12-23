use self::super::store::save as keep;
pub mod store {
    pub fn save() -> i32 { 4 }
}
pub fn direct() -> i32 { self::super::store::save() }
pub fn renamed() -> i32 { keep() }
pub mod deep {
    pub fn two_up() -> i32 { self::super::super::store::save() }
    pub fn one_up() -> i32 { self::super::store::save() }
}
