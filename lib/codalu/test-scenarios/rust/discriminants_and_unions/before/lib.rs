mod size;
use size::{base as start, other};

pub enum Level { Low = start(), High = size::base() + 1 }
pub enum Apart { One = other(), Two }
/// Two views of the same bytes.
#[repr(C)]
pub union Bits { whole: u64, parts: [u8; size::base() as usize] }
pub struct Whole { whole: u64 }
impl Bits { pub fn clear(&mut self) { self.whole = 0; } }
fn build() -> Bits { Bits { whole: 1 } }
fn take(bits: Bits) -> u64 { let Bits { whole } = bits; whole }
fn reset(bits: &mut Bits) { bits.clear(); }
fn apart(w: Whole) -> u64 { let Whole { whole } = w; whole }
