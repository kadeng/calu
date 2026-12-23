import { createStore as makeStore } from "../src/store";
import { describe, expect, it } from "./runner";

describe("a counter", () => {
  it("starts with its count", () => {
    const createStore = () => makeStore(1);
    const Counter = () => createStore().count;
    expect(Counter()).toBe(1);
  });

  it("counts from a negative number", () => {
    const createStore = () => makeStore(-1);
    const Counter = () => createStore().count;
    expect(Counter()).toBe(-1);
  });
});
