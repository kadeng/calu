import { describe, it, onExit } from "./runner";

describe("a store", () => {
  it("adds a row", () => {
    const makeStore = () => 1;
    makeStore();
  });

  it("removes a row", () => {
    const makeStore = () => 2;
    makeStore();
  });

  it.each([1, 2])("keeps a row", (row) => {
    const makeStore = () => row;
    makeStore();
  });

  it("adds a row", function () {
    const makeStore = () => 4;
    makeStore();
  });

  it(`takes ${"any"} row`, () => {
    const makeStore = () => 5;
    makeStore();
  });

  onExit(() => {
    const makeStore = () => 6;
    makeStore();
  });
});
