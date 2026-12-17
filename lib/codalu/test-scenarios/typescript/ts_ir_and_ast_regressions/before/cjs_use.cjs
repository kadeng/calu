const leaf = require("./chain")
function runLeaf() { return leaf() }
function runHelper() { return leaf.helper() }
module.exports = { runLeaf, runHelper }
