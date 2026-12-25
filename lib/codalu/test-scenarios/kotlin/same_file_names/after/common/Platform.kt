package app

expect fun platform(): String

fun greeting() = platform()
