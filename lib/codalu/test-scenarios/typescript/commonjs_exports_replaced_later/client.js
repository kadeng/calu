const byFunction = require("./by_function");
const byArrow = require("./by_arrow_first");
const esImport = require("./es_import");
const byClass = require("./by_class");
const byValue = require("./by_value");
const kept = require("./kept");
function viaFunction() { byFunction.save(); }
function viaArrow() { byArrow.save(); }
function viaEsImport() { esImport.save(); }
function viaClass() { new byClass.Foo().run(); }
function viaValue() { byValue.store.flush(); }
function keptFunction() { kept.save(); }
function keptClass() { new kept.Foo().run(); }
function keptValue() { kept.store.flush(); }
