const short = require("./shorthand");
const { save } = require("./assigned");
function viaShorthand() { short.save(); }
function viaAssigned() { save(); }
function viaValue() { short.disk.flush(); }
const replaced = require("./replaced");
function viaReplaced() { replaced.save(); }
