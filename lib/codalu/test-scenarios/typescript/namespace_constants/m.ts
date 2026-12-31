import { N, Local, Short, top } from "./names";

export function throughImport() { N.viaImport(); }
export function throughMember() { N.viaMember(); }
export function throughOther() { N.other(); }
export function throughChain() { N.chained(); }
export function throughAssigned() { N.assigned(); }
export function throughInner() { N.Inner.deep(); }
export function throughHidden() { Local.hidden(); }
export function throughShort() { Short(); }
export function throughTop() { top(); }
