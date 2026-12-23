import direct from "./cjs"
import { go, chained } from "./barrel"
import { f } from "./barrel2"
import { start, f as far } from "./outer"
import * as barrel from "./barrel"
import { go as localGo } from "./local"
export function callDirect() { direct() }
export function callNamed() { go() }
export function callImported() { f() }
export function callChained() { chained() }
export function callTwoHops() { start(); far() }
export function callNamespace() { barrel.go() }
export function callHelper() { go.helper() }
export function callDirectHelper() { direct.helper() }
export function callLocal() { localGo() }
