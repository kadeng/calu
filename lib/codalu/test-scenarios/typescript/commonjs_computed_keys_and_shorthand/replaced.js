const { save: other } = require("./a");
function save() { return 2; }
module.exports = { save };
if (process.env.OTHER) exports.save = other;
