use crate::codec::{self};
struct Other;
impl Other { fn encode(&self) -> i32 { 3 } }
pub fn call() -> i32 {
    let codec = Other;
    codec::encode() + codec.encode()
}
