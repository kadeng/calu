import type { Router } from "./express"
import { put as store } from "./storage/index.js"
export function install(router:Router) { router.post("/write", store) }
