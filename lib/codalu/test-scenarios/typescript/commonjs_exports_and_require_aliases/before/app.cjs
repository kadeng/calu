const { save: renamedSave } = require("./store")
const { remove } = require("./store")
const props = require("./props")
const runSolo = require("./solo")
function callRenamed() { renamedSave() }
function callAlias() { remove() }
function callProp() { props.ping() }
function callSolo() { runSolo() }
function shadowed(require) {
    const { save } = require("./store")
    return save()
}
module.exports = { callRenamed, callAlias, callProp, callSolo, shadowed }
