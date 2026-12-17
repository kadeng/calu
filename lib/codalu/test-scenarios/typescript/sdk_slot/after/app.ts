import { install } from "./sdk.js"
import type { Sender } from "./sdk.js"
export class Mail { send(message:string) { return message.trim() } }
export class Unused { send(message:string) { return message } }
export function register() { install(new Mail()) }
export function dispatch(sender: Sender) { sender.send("go") }
