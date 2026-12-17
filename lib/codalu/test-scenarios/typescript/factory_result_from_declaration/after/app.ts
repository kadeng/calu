import { getAccount, getSession } from "./client"
export function refreshAccount() { return getAccount().refresh() }
export function refreshSession() { return getSession().refresh() }
