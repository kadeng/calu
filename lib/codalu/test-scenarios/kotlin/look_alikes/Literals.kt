package look

import far.each as every
import kotlinx.coroutines.flow.MutableStateFlow

data class State(val open: Boolean) {
    fun closed() = 1
}

class Door {
    fun closed() = 2
}

fun update(door: Door, block: (Door) -> Int) = block(door)

fun library(states: MutableStateFlow<State>) = states.update { it.also { s -> s.closed() } }

fun project(door: Door) = update(door) { it.closed() }

fun renamed() = every { it.closed() }

fun interface Painter {
    fun Door.paint(): Int
}

fun painted() = Painter { closed() }
