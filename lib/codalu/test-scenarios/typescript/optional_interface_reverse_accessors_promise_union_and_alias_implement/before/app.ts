export interface Hooks { onClose?(): void }
// codalu: implements Hooks
export class HookImpl { onClose(): void {} }
export class DirectImpl { onClose(): void {} }
export function stop(h: Hooks): void { h.onClose?.() }
export function boot(): void { stop(new DirectImpl()) }

export interface HasVal { val: number }
export class RevVal {
    set val(_v: number) {}
    get val(): number { return 1 }
}
export function readVal(h: HasVal): number { return h.val }

export class Uploaded { open(): void {} }
export class Local { open(): void {} }
async function getOpt(): Promise<Uploaded | null> { return new Uploaded() }
async function getEither(c: boolean): Promise<Uploaded | Local> {
    return c ? new Uploaded() : new Local()
}
export async function usePromises(c: boolean): Promise<void> {
    (await getOpt())?.open();
    (await getEither(c)).open();
}

export interface Alpha { run(): void }
export type AlphaAlias = Alpha
// codalu: implements AlphaAlias
export class ViaAlias { run(): void {} }
