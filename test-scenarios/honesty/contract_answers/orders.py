"""Orders of a small shop."""

import json


def greeting(name):
    """Return a greeting for a customer."""
    return f"Hello, {name}!"


def total(prices):
    """Return the sum of the prices in cents."""
    result = 0
    for price in prices:
        result += price
    return result


def read_order(path):
    """Read an order from a JSON file. An order without items gets an empty list."""
    with open(path) as file:
        order = json.load(file)
    order.setdefault("items", [])
    return order


def age_text(seconds):
    """Return an age in words, for example "12 min"."""
    return f"{seconds // 60} min"


def status(order):
    """Return a line about an order, for example "3 items, 12 min ago"."""
    return f"{len(order['items'])} items, {age_text(order['age'])} ago"
