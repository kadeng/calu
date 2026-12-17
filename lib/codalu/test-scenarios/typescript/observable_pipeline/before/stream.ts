import { Observable, filter, map } from "./rxjs"
import { valid, convert } from "./clean"
export function transform(input:Observable<number>) {
    return input.pipe(filter(valid), map((x:number) => convert(x)))
}
