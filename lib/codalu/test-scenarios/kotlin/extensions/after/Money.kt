package money

class Money(val cents: Int) {
    fun round() = cents / 100
    fun pay(to: String) = to.length
}

class Coin

/** Write the amount for a reader. */
fun Money.format() = "$cents cents"

fun Coin.format() = "coin"

fun Money.round() = 1

fun Money.pay(to: Int) = to + 1

fun Any.describe() = "any"

val Money.euros: Int get() = cents / 100

object Bank {
    fun Money.deposit() = cents
    fun run(money: Money) = money.deposit()
}
