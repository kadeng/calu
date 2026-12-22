"""Words for the customer.

The texts are in English, and the customer sees every one of them."""

from html import escape

# The first word the customer sees.
GREETING = "hello"


def greet(name):
    """Return the greeting for a customer."""
    return f"{GREETING} {escape(name)}"
