pub enum Status { Active, Done(u32), Failed { code: u32, more: u32 } }
pub enum Other { Active, Done(u32) }
pub struct Point { pub x: u32 }
pub struct Unit;
