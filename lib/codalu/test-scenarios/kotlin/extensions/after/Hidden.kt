package hidden

import money.Money

fun Money.format() = "another extension"

fun hidden(money: Money) = money.format()
