import { save } from "./a";
module.exports = { save };
if (process.env.X) module.exports.save = () => 2;
