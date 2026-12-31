import { save as store, drop } from "./a";
import * as a from "./a";

export namespace N {
  export const viaImport = store;
  export const viaMember = a.save;
  export const other = drop;
  export const chained = viaImport;
  export let assigned: any;
  assigned = store;
  export namespace Inner { export const deep = viaImport; }
}
export namespace Local {
  // This `store` hides the import.
  const store = drop;
  export const hidden = store;
}
export import Short = N.viaImport;
export const top = N.viaMember;
