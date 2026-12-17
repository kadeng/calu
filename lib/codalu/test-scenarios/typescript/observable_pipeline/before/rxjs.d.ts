export interface Observable<T> {
    pipe(...steps: Array<(item:T) => unknown>): Observable<T>
}
export declare function filter<T>(fn: (value:T) => boolean): (value:T) => T
export declare function map<T>(fn: (value:T) => T): (value:T) => T
