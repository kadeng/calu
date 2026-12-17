struct Message;
struct Buffer;
impl Message {
    fn clear(&self) -> bool { false }
    fn reset(&self) -> bool { self.clear() }
}
impl Buffer { fn clear(&self) -> bool { false } }
fn display(m: &Message) -> bool { m.clear() }
fn cleanup(b: &Buffer) -> bool { b.clear() }
fn twice(m: &&Message) -> bool { m.clear() }
