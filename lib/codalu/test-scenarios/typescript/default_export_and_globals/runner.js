// A CommonJS module as many libraries write it: it keeps references to globals, which this
// project does not define, and exports one function that has members.
var Date = global.Date;
var setTimeout = global.setTimeout;
var clearTimeout = global.clearTimeout;
var setInterval = global.setInterval;
var clearInterval = global.clearInterval;
var setImmediate = global.setImmediate;
var clearImmediate = global.clearImmediate;
var queueMicrotask = global.queueMicrotask;
var toString = Object.prototype.toString;
var hasOwn = Object.prototype.hasOwnProperty;

module.exports = Runner;

function Runner(title) {
  this.title = title;
  this.started = new Date();
  this.timer = setTimeout(tick, 10);
}

function tick() {
  clearTimeout(this.timer);
  setImmediate(tick);
}

Runner.create = function create(title) {
  return new Runner(title);
};
