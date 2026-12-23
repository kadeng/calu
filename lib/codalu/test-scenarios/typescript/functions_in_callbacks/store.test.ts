import { describe, it, registry, render } from "./runner";

describe("functions that stay inside", () => {
  const makeStore = () => ({ count: 0 });

  it("is called in another callback", () => {
    makeStore();
  });

  it("is called beside a block", () => {
    if (registry.debug) {
      const inBlock = () => 1;
      inBlock();
    }
    function hoisted() {
      return 2;
    }
    [1, 2].map(() => hoisted());
  });
});

describe("functions that get out", () => {
  it("returns one", () => {
    const returned = () => 1;
    returned();
    return returned;
  });

  it("passes one on from a block", () => {
    for (const each of [1, 2]) {
      const passed = () => each;
      render(passed);
    }
  });

  it("stores one", () => {
    const stored = () => 1;
    registry.any = { stored };
  });
});
