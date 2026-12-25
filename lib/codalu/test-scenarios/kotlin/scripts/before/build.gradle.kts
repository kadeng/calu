val version = names("app")

fun names(name: String) = name + "-1"

if (version is String) {
    println(names(version))
}
