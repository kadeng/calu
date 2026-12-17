pub enum Status { Active, Done(u32), Failed { code: u32 } }
pub enum Other { Active }
impl Status { pub fn is_ok(&self) -> bool { false } }
