export class Local { open() { return 1 } }
export class Uploaded { open() { return 2 } }
export async function remote(): Promise<Uploaded> { return new Uploaded() }
export async function cache(): Promise<Local> { return new Local() }
