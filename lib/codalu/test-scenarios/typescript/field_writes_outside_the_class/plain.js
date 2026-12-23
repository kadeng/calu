import { A, B, Box } from "./box";

class Own extends Box {
  constructor() { super(); this.other = new B(); }
  run() { this.other.save(); }
}
class Alone {
  constructor() { this.other = new B(); }
  run() { this.other.save(); }
}
