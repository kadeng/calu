export { save as "x-y", 'drop' as save } from "./a";
export * as "every-thing" from './a';
import { save as own } from "./a";
export { own as "my own" };
