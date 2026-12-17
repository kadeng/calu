export async function loadCall(): Promise<void> {
    const m = await import("./mod")
    m.save()
}
export async function loadSideEffect(): Promise<void> {
    await import("./mod")
}
export async function loadDynamic(path: string): Promise<void> {
    await import(path)
}
