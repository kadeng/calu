class Disk { flush() { return 1; } }
class Tape { flush() { return 1; } }
class Foo { run() { return 1; } }
const store = new Disk();
function save() { return 1; }
module.exports = { Disk, Tape, Foo, store, save };
