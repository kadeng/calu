"""Words for the customer.

Every text is in English."""

from html import escape

# The greeting comes first.
GREETING = "hello"


def greet(name):
    """Return the greeting for a customer."""
    return f"{GREETING} {escape(name)}"
