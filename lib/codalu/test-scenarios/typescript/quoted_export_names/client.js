import { 'x-y' as s, "save" as d, "my own" as mine, 'every-thing' as all } from './barrel';
export function throughBarrel() { s(); }
export function swapped() { d(); }
export function throughLocal() { mine(); }
export function throughNamespace() { all.save(); }
