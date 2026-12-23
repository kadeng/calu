import * as tools from "./tools";
import { factory as build, mk } from "./tools";

@(build()) export class Parenthesized {}
@(mk().dec) export class OfResult {}
export class Members {
  @((mk().dec)) field = 1;
  @tools.plain method(): void {}
}
