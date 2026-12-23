import * as middleware from "../src/middleware";
import { persist, storage } from "../src/middleware";
import { Button, Panel } from "../src/widgets";

export function byName() {
  return persist(storage(1).read());
}

export function byNamespace() {
  return middleware.persist(1);
}

export function byStatic() {
  Button.create().press();
}

export function byInheritedStatic() {
  return Panel.create();
}
