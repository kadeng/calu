package app

import api.Client
import api.send

fun main() = send("imported") + Client().close()
