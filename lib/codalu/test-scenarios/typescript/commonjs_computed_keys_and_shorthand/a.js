class Disk { flush() { return 1; } }
class Tape { flush() { return 1; } }
function mk() { return "k"; }
function save() { return 1; }
module.exports = { Disk, Tape, mk, save };
