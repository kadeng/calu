import { save as persist } from "@/storage"
import { fmt } from "@utils"
export function run(v: string): void { persist(fmt(v)) }
