import { createStore as makeStore } from "../src/store";
import { describe, expect, it } from "./runner";

describe("a counter", () => {
  it("counts from zero", () => {
    const createStore = () => makeStore(0);
    const Counter = () => createStore().count;
    [0].forEach((count) => expect(Counter()).toBe(count));
  });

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
