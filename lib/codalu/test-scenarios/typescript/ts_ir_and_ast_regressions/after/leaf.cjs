function leafFn() { return 1 }
function helperFn() { return 2 }
module.exports = leafFn
module.exports.helper = helperFn
