export interface Saver { save(): void }
export class Disk implements Saver { save(): void { return } }
export class Other { save(): void {} }
export interface Holder { item?: Disk | Other }
export function viaNonNull(d: Disk | null): void { d!.save!() }
export function viaOptCast(h: Holder | null): void { (h?.item as Disk).save() }
export function viaAngleCast(h: Holder | null): void { (<Disk>h?.item).save() }
export function viaSatisfies(): void {
    const ok = new Disk() satisfies Saver
    ok.save()
}
export function negativeAsConst(h: Holder | null): void {
    const c = (h?.item as const)
    return void c
}
