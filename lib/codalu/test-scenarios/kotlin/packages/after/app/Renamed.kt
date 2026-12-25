package shop.app

import shop.remote.save
import shop.store.save as keep

fun renamed() = keep("the import has another name")

fun other() = save("the function of the other package")
