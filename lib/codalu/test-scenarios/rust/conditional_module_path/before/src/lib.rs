#[cfg_attr(unix, path = "imp_unix.rs")]
mod imp;
#[cfg_attr(unix, cfg_attr(feature = "fast", path = "sys_fast.rs"))]
#[cfg_attr(windows, path = "sys_windows.rs")]
mod sys;
#[cfg_attr(docsrs, doc(hidden))]
mod plain;
#[cfg_attr(unix, path = "other")]
mod inl {
    pub mod z;
    pub fn q() {
        z::go();
    }
}
mod outer {
    #[cfg_attr(unix, cfg_attr(feature = "fast", path = "fast"))]
    pub mod deep {
        pub fn f() {}
    }
    #[cfg_attr(docsrs, doc(hidden))]
    pub mod still {
        pub fn f() {}
    }
}

use imp::go as start;

pub fn run() {
    imp::go();
}
pub fn renamed() {
    start();
}
pub fn system() {
    sys::go();
}
pub fn unconditional() {
    plain::go();
}
