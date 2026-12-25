package app

import money.Bank
import money.Coin
import money.Money
import money.euros
import money.format
import money.format as show
import money.pay
import money.round
import money.describe

fun formatted(money: Money) = money.format()

fun renamed(money: Money) = money.show()

fun coin(coin: Coin) = coin.format()

fun safe(money: Money?) = money?.format()

fun memberFirst(money: Money) = money.round()

fun either(money: Money) = money.pay("text or number")

fun described(money: Money) = money.describe()

fun Money.implicit() = format()

fun euros(money: Money) = money.euros

fun reference() = Money::format

fun inBank(money: Money) = with(Bank) { money.deposit() }

fun text(value: String) = value.format()
