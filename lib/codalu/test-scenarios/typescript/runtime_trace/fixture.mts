// Record the caller line with V8, independently of Codalu's source ranges.
function entered(target:string) {
    Error.prepareStackTrace = (_, frames) => frames
    const frame = new Error().stack[2]
    console.log(JSON.stringify([frame.getFunctionName(), target, frame.getLineNumber()]))
}

interface Sink { send(n:number):void }
class Base { send(n:number) { entered('Base.send') } }
class Local extends Base { send(n:number) { entered('Local.send') } }
class Other { send(n:number) { entered('Other.send') } }

function runBase(s:Base) { s.send(1) }
function runRole(s:Sink) { s.send(2) }
function dynamic(s:any) { s.send(3) }
function issue() {
    const value = new Local()
    runBase(value)
    runRole(value)
    dynamic(new Other())
    value["send"](4)
    const rows: Local[] = [value]
    for (const item of rows) item.send(5)
    const other = new Other()
    other?.send(6)
}
issue()
