"""Iteration, callbacks, traits and library calls in small Rust projects.

Each scenario writes synthetic Rust files to a temporary directory and runs
four local ``codalu`` workers without compiling or executing fixture code.
The std examples use Rust's own interfaces; third-party examples define the
part of each API the caller needs in local modules so every project stands alone.
"""

from test_rust_programs import RustProgram


class RustIteration(RustProgram):
    """Check both loop bodies and the points where callbacks are chosen."""

    def test_for_loops(self):
        """A borrowed slice and an owned vector both carry concrete element types."""
        source = """struct Order;
struct Note;
impl Order { fn check(&self) -> bool { true } }
impl Note { fn check(&self) -> bool { false } }
fn pending(orders: &[Order]) { for order in orders { order.check(); } }
fn archived(orders: Vec<Order>) { for order in orders { order.check(); } }
fn annotate(notes: Vec<Note>) { for note in notes { note.check(); } }
fn iterated(orders: &[Order]) { for order in orders.iter() { order.check(); } }
"""
        target = "crate.Order.check"
        review = self.change(source, "true", "false", target)
        self.assert_calls(
            review,
            target,
            [
                ("crate.pending", "reaches"),
                ("crate.archived", "reaches"),
                ("crate.annotate", "ruled_out"),
                ("crate.iterated", "unknown"),
            ],
        )

    def test_for_each_closure(self):
        """A closure can capture a receiver even when the iterator item is unknown."""
        source = """struct Sink { sum: u32 }
impl Sink { fn record(&mut self, n: u32) { self.sum += n; } }
fn process(sink: &mut Sink, rows: &[u32]) {
    rows.iter().for_each(|row| sink.record(*row));
}
"""
        target = "crate.Sink.record"
        review = self.change(source, "+= n", "+= n * 2", target)
        self.check_use(review, target, "crate.process", nested=True)

    def test_for_each_function_item(self):
        """A method passed by name is a choice made in drain."""
        source = """struct Page { dirty: bool }
impl Page { fn flush(&mut self) { self.dirty = false; } }
fn drain(pages: &mut [Page]) { pages.iter_mut().for_each(Page::flush); }
"""
        target = "crate.Page.flush"
        review = self.change(source, "= false", "= true", target)
        self.check_use(review, target, "crate.drain", kinds=("reference",))

    def test_filter_map_and_fold(self):
        """Nested iterator adapters can select two different functions in one line."""
        source = """fn parse(s: &str) -> Option<u32> { s.parse().ok() }
fn add(n: u32, next: u32) -> u32 { n + next }
fn total(input: &str) -> u32 {
    input.lines().filter_map(parse).fold(0, add)
}
"""
        parse, add = "crate.parse", "crate.add"
        review = self.compare(
            {"lib.rs": source},
            {"lib.rs": source.replace("n + next", "n.saturating_add(next)")},
            [parse, add],
        )
        for target in (parse, add):
            self.check_use(review, target, "crate.total", kinds=("reference",))

    def test_map_values_and_enumerate(self):
        """A chain of standard iterators and tuple unpacking may hide the item type."""
        source = """use std::collections::BTreeMap;
struct Job;
impl Job { fn send(&self, seq: usize) -> usize { seq + 1 } }
fn replay(pending: &BTreeMap<u64, Job>) {
    for (i, job) in pending.values().enumerate() { job.send(i); }
}
"""
        target = "crate.Job.send"
        review = self.change(source, "seq + 1", "seq", target)
        self.check_use(review, target, "crate.replay", answers=("unknown",))


class RustStandardContracts(RustProgram):
    """The language can invoke library trait methods without spelling their names."""

    def check_contract(self, review, target, declaration, owner):
        """Require a standard trait obligation without a fabricated direct call.

        Args:
            review: The result of comparing the two programs.
            target: Changed implementation method.
            declaration: Expected method in the standard library.
            owner: Function using the method implicitly.
        """
        for old in (True, False):
            pairs = review.obligations(old=old)
            self.assertIn((target, declaration), pairs)
            self.assertEqual(review.sites(target, old=old, owner=owner, kind="call"), [])

    def test_iterator_next(self):
        """A for loop consumes a custom Iterator even without a visible next call."""
        source = """struct Countdown(u32);
impl Iterator for Countdown {
    type Item = u32;
    fn next(&mut self) -> Option<u32> {
        self.0 = self.0.checked_sub(1)?;
        Some(self.0)
    }
}
fn consume(counter: Countdown) -> u32 {
    let mut sum = 0;
    for n in counter { sum += n; }
    sum
}
"""
        target = "crate.Countdown.next"
        review = self.change(source, "checked_sub(1)", "checked_sub(2)", target)
        self.check_contract(review, target, "std.iter.Iterator.next", "crate.consume")

    def test_into_iterator(self):
        """The first step in a for loop can consume a project-defined collection."""
        source = """struct Batch(u8);
impl IntoIterator for Batch {
    type Item = u8;
    type IntoIter = std::ops::Range<u8>;
    fn into_iter(self) -> Self::IntoIter { 0..self.0 }
}
fn visit(batch: Batch) { for index in batch { let _ = index; } }
"""
        target = "crate.Batch.into_iter"
        review = self.change(source, "0..self.0", "1..self.0", target)
        self.check_contract(review, target, "std.iter.IntoIterator.into_iter", "crate.visit")

    def test_unrelated_next(self):
        """An inherent method named next acquires no iterator obligation."""
        source = """struct Playlist;
impl Playlist { fn next(&self) -> &'static str { "title" } }
fn preview(list: &Playlist) -> &'static str { list.next() }
"""
        target = "crate.Playlist.next"
        review = self.change(source, '"title"', '"song"', target)
        self.assertFalse(any(impl == target for impl, _ in review.obligations()))
        self.check_use(review, target, "crate.preview")

    def test_drop_on_return(self):
        """Leaving the guard's scope invokes its Drop implementation."""
        source = """struct Guard<'a>(&'a mut bool);
impl Drop for Guard<'_> {
    fn drop(&mut self) { *self.0 = false; }
}
fn with_guard(active: &mut bool) { let _guard = Guard(active); }
"""
        target = "crate.Guard.drop"
        review = self.change(source, "= false", "= true", target)
        self.check_contract(review, target, "std.ops.Drop.drop", "crate.with_guard")

    def test_display(self):
        """Formatting a value binds its Display implementation."""
        source = """use std::fmt;
struct Receipt(u32);
impl fmt::Display for Receipt {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(out, "{}", self.0)
    }
}
fn print_total(item: Receipt) -> String { format!("{item}") }
"""
        target = "crate.Receipt.fmt"
        review = self.change(source, '"{}"', '"{} EUR"', target)
        self.check_contract(review, target, "std.fmt.Display.fmt", "crate.print_total")

    def test_index(self):
        """Subscript syntax selects Index::index on a project type."""
        source = """struct Samples([u32; 8]);
impl std::ops::Index<usize> for Samples {
    type Output = u32;
    fn index(&self, n: usize) -> &u32 { &self.0[n] }
}
fn first(xs: &Samples) -> u32 { xs[0] }
"""
        target = "crate.Samples.index"
        review = self.change(source, "self.0[n]", "self.0[n % 8]", target)
        self.check_contract(review, target, "std.ops.Index.index", "crate.first")

    def test_from_via_into(self):
        """The standard blanket Into implementation can invoke From."""
        source = """struct Page(u32);
impl From<u16> for Page {
    fn from(n: u16) -> Self { Page(n as u32) }
}
fn current(n: u16) -> Page { n.into() }
"""
        target = "crate.Page.from"
        review = self.change(source, "Page(n as u32)", "Page(n as u32 + 1)", target)
        self.check_contract(review, target, "std.convert.From.from", "crate.current")


class RustCallbacks(RustProgram):
    """Review the code choosing a function and any calls inside the callback."""

    def test_named_move_closure(self):
        """The closure body runs later and can still reach a project function."""
        source = """fn label(n: u32) -> String { n.to_string() }
fn make_title(offset: u32) -> impl Fn(u32) -> String {
    let title = move |n| label(n + offset);
    title
}
fn show() -> String { let render = make_title(1); render(7) }
"""
        target = "crate.label"
        review = self.change(source, "n.to_string()", "(n + 1).to_string()", target)
        self.check_use(review, target, "crate.make_title", nested=True)
        self.assertEqual(review.sites(target, owner="crate.show"), [])

    def test_callback_parameter_shadowing(self):
        """A parameter sharing a function's name can carry that function or another."""
        source = """fn score(n: u32) -> u32 { n * 2 }
fn apply(score: fn(u32) -> u32, n: u32) -> u32 { score(n) }
fn weighted(n: u32) -> u32 { apply(score, n) }
fn plain(n: u32) -> u32 { apply(|x| x, n) }
"""
        target = "crate.score"
        review = self.change(source, "* 2", "* 3", target)
        self.check_use(review, target, "crate.apply", answers=("unknown",))
        self.check_use(review, target, "crate.weighted", kinds=("reference",))
        self.assertEqual(review.sites(target, owner="crate.plain"), [])

    def test_generic_fn_mut(self):
        """An iterator visitor chosen by the caller can be invoked many times."""
        source = """fn record(item: u8) -> u8 { item + 1 }
fn walk<F: FnMut(u8) -> u8>(xs: &[u8], mut action: F) -> Vec<u8> {
    let mut out = Vec::new();
    for x in xs { out.push(action(*x)); }
    out
}
fn migrate(rows: &[u8]) -> Vec<u8> { walk(rows, record) }
"""
        target = "crate.record"
        review = self.change(source, "+ 1", "+ 2", target)
        self.check_use(review, target, "crate.migrate", kinds=("reference",))
        self.assertEqual(review.sites(target, owner="crate.walk"), [])

    def test_boxed_callback(self):
        """The factory selects which function to store in a trait object."""
        source = """fn parse(s: &str) -> usize { s.len() }
fn trimmed(s: &str) -> usize { s.trim().len() }
fn parser(strict: bool) -> Box<dyn Fn(&str) -> usize> {
    if strict { Box::new(trimmed) } else { Box::new(parse) }
}
"""
        target = "crate.parse"
        review = self.change(source, "{ s.len()", "{ s.chars().count()", target)
        self.check_use(review, target, "crate.parser", kinds=("reference",))

    def test_static_registry(self):
        """A function stored in a static table is reported at the initializer, not at indexing."""
        source = """fn record() -> u8 { 1 }
fn report() -> u8 { 2 }
static HANDLERS: [fn() -> u8; 2] = [record, report];
fn run(index: usize) -> u8 { HANDLERS[index]() }
"""
        target = "crate.record"
        review = self.change(source, "{ 1 }", "{ 3 }", target)
        choices = review.sites(target, kind="reference")
        self.assertEqual(len(choices), 1, choices)
        self.assertIn(choices[0]["owner"], {"crate", "crate.HANDLERS"})
        self.assertEqual(choices[0]["answer"], "reaches")
        self.assertEqual(review.sites(target, owner="crate.run"), [])

    def test_thread_spawn(self):
        """The function passed to a thread is selected by the spawning unit."""
        source = """use std::thread;
fn refresh() -> u32 { 1 }
fn schedule() -> thread::JoinHandle<u32> { thread::spawn(refresh) }
"""
        target = "crate.refresh"
        review = self.change(source, "{ 1 }", "{ 2 }", target)
        self.check_use(review, target, "crate.schedule", kinds=("reference",))

    def test_choose_strategy(self):
        """The sort helper uses a generic strategy. The report chooses the concrete one."""
        source = """use std::cmp::Ordering;
trait Comparator {
    /// Compare two strings.
    fn compare(&self, a: &str, b: &str) -> Ordering;
}
struct ByLength { descending: bool }
impl Comparator for ByLength {
    fn compare(&self, a: &str, b: &str) -> Ordering {
        let order = a.len().cmp(&b.len());
        if self.descending { order.reverse() } else { order }
    }
}
fn sort(rows: &mut [&str], strategy: &dyn Comparator) {
    rows.sort_by(|a, b| strategy.compare(a, b))
}
fn report(rows: &mut [&str]) { sort(rows, &ByLength { descending: false }); }
"""
        target = "crate.ByLength.compare"
        review = self.change(
            source,
            "a.len().cmp(&b.len())",
            "a.chars().count().cmp(&b.chars().count())",
            target,
            selectors=True,
        )
        self.assertIn((target, "crate.Comparator.compare"), review.obligations())
        self.check_use(review, target, "crate.sort", answers=("covered",), nested=True)
        self.check_use(review, target, "crate.report", kinds=("select",))
