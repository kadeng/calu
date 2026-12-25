package app

import lib.Fast
import lib.Forwarding
import lib.Model
import lib.Pair2
import lib.Plain
import lib.chosen
import lib.speed

fun made() = Model.make()

fun forwarded(runner: Forwarding) = runner.run()

fun taken(pair: Pair2): Int {
    val (a, b) = pair
    return a + b
}

fun inferred() = chosen().run()

fun extended(fast: Fast) = fast.speed()

fun unread(job: elsewhere.Job) = job.run()

fun literal() = with(Plain()) { run() }
