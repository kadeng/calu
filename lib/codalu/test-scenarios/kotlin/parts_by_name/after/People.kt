package people

class Mail {
    fun send() = 1
}

class Letter {
    fun send() = 2
}

class Person {
    val mail: Mail get() = build()
    val name: String get() = "a"
    fun load(mail: Mail) = this
    operator fun component1() = mail
}

class Firm {
    val mail: Letter get() = Letter()
}

fun build() = Mail()
