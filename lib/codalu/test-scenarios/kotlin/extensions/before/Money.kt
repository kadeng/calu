package money

class Money(val cents: Int) {
    fun round() = cents / 100
    fun pay(to: String) = to.length
}

class Coin

/** Write the amount for a reader. */
fun Money.format() = "$cents"

fun Coin.format() = "coin"

fun Money.round() = 0

fun Money.pay(to: Int) = to

fun Any.describe() = "any"

val Money.euros: Int get() = cents / 100

object Bank {
    fun Money.deposit() = cents
    fun run(money: Money) = money.deposit()
}
