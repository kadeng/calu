"""Orders, with values of a plugin that is loaded by name."""

import importlib

plugin = importlib.import_module("shop_plugin")
TOTAL = plugin.limit()


def room(used):
    """Return how much of the total is left."""
    return TOTAL - used


class Order:
    """An order with the size the plugin allows."""

    size = plugin.limit()


def split(amount, part=plugin.limit()):
    """Return how many parts an amount needs."""
    return amount // part


def spare():
    """Return nothing in stock."""
    return 0
