import { createStorage, persist } from "../src/middleware/persist";
import * as module from "../src/middleware/persist";
import { create } from "../src/widgets/Button";

export function direct() {
  return persist(createStorage(1).read());
}

export function wholeModule() {
  return module.persist(1) + module.createStorage(2).read();
}

export function helper() {
  return create();
}
