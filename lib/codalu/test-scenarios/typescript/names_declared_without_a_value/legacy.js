var helper;
function helper() {}
var chosen;
var chosen = helper;
export function viaFunction() { helper(); }
export function viaAlias() { chosen(); }
