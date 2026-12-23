const { save } = require("./a");
if (process.env.X) exports.save = () => 2;
else exports.save = save;
