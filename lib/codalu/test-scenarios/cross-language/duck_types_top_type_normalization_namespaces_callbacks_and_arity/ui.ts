export class Conn { close(): void {} }
export function typedItems(items: Conn[], bag: any | null): void {
    items.forEach(item => item.close());
    bag.flush();
}
export function untypedItems(raw: any[]): void {
    raw.forEach(x => x.close());
}
