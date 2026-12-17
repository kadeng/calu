import { save } from "./diamond"
import * as cyc from "./cycle_b"
export function useAll(): void { save(); cyc.save() }
