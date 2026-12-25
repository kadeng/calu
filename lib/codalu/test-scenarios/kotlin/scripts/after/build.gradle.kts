val version = names("app")

fun names(name: String) = name + "-2"

if (version is String) {
    println(names(version))
}
