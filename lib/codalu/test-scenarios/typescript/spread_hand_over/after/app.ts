import * as sinks from "./sinks"
export function spreads(numbers: number[]) {
    sinks.two(...numbers, new sinks.AfterSpread())
    sinks.early(new sinks.BeforeSpread(), ...numbers, new sinks.TooLate())
}
