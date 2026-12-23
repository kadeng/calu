const { Tape, store } = require("./a");
module.exports = { store };
if (process.env.X) exports.store = new Tape();
function inside() { store.flush(); }
