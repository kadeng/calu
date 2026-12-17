import { remote, cache } from "./models"
export async function view() { return (await remote()).open() }
export async function offline() {
    const file = await cache()
    return file.open()
}
