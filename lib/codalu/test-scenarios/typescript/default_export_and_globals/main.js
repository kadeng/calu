var Runner = require("./runner");

function known() {
  return Runner.create("a");
}

function unknown() {
  return Runner.missing("a");
}
