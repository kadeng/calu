import { createStore } from "../src/store";
import { expect, it } from "./runner";

function setup() {
  return createStore(3);
}

it("has the count it was given", () => {
  expect(setup().count).toBe(3);
});
