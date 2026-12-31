const { fallback: backup, unrelated } = require("./b");
const { save = backup } = require("./a");
const { save: renamed = backup } = require("./a");
const { drop } = require("./a");

function direct() { save(); }
function throughRenamed() { renamed(); }
function withoutDefault() { drop(); }
async function dynamic() {
  const { save = backup } = await import("./a");
  save();
}
function nested() {
  const { ops: { save } = { save: backup } } = require("./a");
  save();
}
