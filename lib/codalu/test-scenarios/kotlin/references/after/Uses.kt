package uses

import refs.Files
import refs.Marker
import refs.Reader
import refs.save

fun passed(names: List<String>) = names.map(::save)

fun ofObject(names: List<String>) = names.map(Files::open)

fun ofValue(reader: Reader, names: List<String>) = names.map(reader::read)

fun ofClass() = Reader::read

fun inText(name: String) = "saved ${save(name)} of $name"

fun created() = Reader.create().read("x")

fun createdByName() = Reader.Factory.create()

fun type() = Reader::class

fun byText() = "refs.Reader"

@Marker("refs")
fun marked() = 1
