pub struct Tools {
    pub double: fn(i32) -> i32,
    pub handle: fn(i32) -> i32,
}

pub fn run(tools: &Tools, double: fn(i32) -> i32, handle: fn(i32) -> i32) -> i32 {
    (tools.double)(1) + double(1) + (tools.handle)(1) + handle(1)
}
