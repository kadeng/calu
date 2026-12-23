// A script without strict mode: a function declared in a block is there after the block too.
setup(function () {
  if (window.debug) {
    function dump() {}
  }
  dump();
});

if (window.debug) {
  function trace() {}
}
