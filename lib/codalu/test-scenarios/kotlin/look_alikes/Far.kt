package far

import look.Door

fun each(block: (Door) -> Int) = block(Door())
