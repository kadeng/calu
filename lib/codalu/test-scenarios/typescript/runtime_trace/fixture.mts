// Record the caller line with V8, independently of Codalu's source ranges.
function entered(target:string) {
    Error.prepareStackTrace = (_, frames) => frames
    const frames = new Error().stack
    const callSite = frames[2]
    let owner = callSite.getFunctionName()
    for (let i = 3; !owner && i < frames.length; i++) {
        const name = frames[i].getFunctionName()
        if (name && name !== 'forEach') owner = name
    }
    console.log(JSON.stringify([owner, target, callSite.getLineNumber()]))
}

interface Sink { send(n:number):void }
class Base { send(n:number) { entered('Base.send') } }
class Local extends Base {
    send(n:number) { entered('Local.send') }
    get label(): string { entered('Local.label'); return 'local' }
    static make(): Local { entered('Local.make'); return new Local() }
}
class Other { send(n:number) { entered('Other.send') } }

function helper(n:number): number { entered('helper'); return n + 1 }
function makeLocal(): Local { return Local.make() }
function runBase(s:Base) { s.send(1) }
function runRole(s:Sink) { s.send(2) }
function runUnion(s:Local | Other) { s.send(7) }
function dynamic(s:any) { s.send(3) }
function runCallback(items:Local[]) {
    items.forEach((item) => { item.send(8) })
}
function runDestructure(pair:[Local, Other]) {
    const [first, second] = pair
    first.send(9)
    second.send(10)
}
async function runAsync(s:Local) {
    const label = s.label
    if (label) s.send(helper(11))
}
async function issue() {
    const value = makeLocal()
    runBase(value)
    runRole(value)
    runUnion(value)
    runUnion(new Other())
    dynamic(new Other())
    value["send"](4)
    const rows: Local[] = [value]
    for (const item of rows) item.send(5)
    runCallback(rows)
    runDestructure([value, new Other()])
    const other = new Other()
    other?.send(6)
    await runAsync(value)
}
issue()
