const { mk: key } = require("./a");
module.exports = { [key()]() { return 1; } };
