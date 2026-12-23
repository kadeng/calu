const { save } = require("./a");
exports.save = save;
if (process.env.X) exports.save = function () { return 2; };
function inside() { save(); }
