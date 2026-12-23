pub mod traits {
    pub trait Clone { fn clone(&self) -> Self; }
}
pub mod direct {
    use std::fmt::*;
    pub struct Foo;
    impl Display for Foo {
        fn fmt(&self, f: &mut Formatter<'_>) -> Result { f.write_str("foo") }
    }
    impl Clone for Foo {
        fn clone(&self) -> Self { Foo }
    }
    impl Default for Foo {
        fn default() -> Self { Foo }
    }
    impl Drop for Foo {
        fn drop(&mut self) {}
    }
    impl Unheard for Foo {
        fn unheard(&self) {}
    }
    pub fn boot() -> Foo { Foo::default() }
}
pub mod two_globs {
    use core::fmt::*;
    use std::io::prelude::*;
    pub struct Bar;
    impl From<u8> for Bar {
        fn from(_: u8) -> Self { Bar }
    }
    impl Iterator for Bar {
        type Item = u8;
        fn next(&mut self) -> Option<u8> { None }
    }
}
pub mod project_glob {
    use crate::traits::*;
    use std::fmt::*;
    pub struct Mine;
    impl Clone for Mine {
        fn clone(&self) -> Self { Mine }
    }
}
pub mod unknown_glob {
    use other_crate::*;
    use std::fmt::*;
    pub struct Theirs;
    impl Clone for Theirs {
        fn clone(&self) -> Self { Theirs }
    }
}
pub mod named_import {
    use crate::traits::*;
    use other_crate::*;
    use std::fmt::Display;
    pub struct Named;
    impl Display for Named {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { f.write_str("n") }
    }
}
pub mod local_trait {
    use std::fmt::*;
    pub trait Clone { fn clone(&self) -> Self; }
    pub struct Own;
    impl Clone for Own {
        fn clone(&self) -> Self { Own }
    }
}
pub mod either_import {
    #[cfg(unix)]
    use left_crate::Clone;
    #[cfg(not(unix))]
    use right_crate::Clone;
    use std::fmt::*;
    pub struct Either;
    impl Clone for Either {
        fn clone(&self) -> Self { Either }
    }
}
pub mod edited {
    use std::fmt::Display;
    pub struct Late;
    impl Clone for Late {
        fn clone(&self) -> Self { Late }
    }
}
