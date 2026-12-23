const { Foo } = require("./a");
exports.Foo = Foo;
if (process.env.X) exports.Foo = class { run() { return 2; } };
