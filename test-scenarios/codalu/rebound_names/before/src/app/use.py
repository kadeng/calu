from pkg import fetch
from pkg.network import fetch as from_network
from pkg.shapes import Coin, Round


def load(url):
    """Fetch the page from the network."""
    return fetch(url)


def raw(url):
    """Fetch the page from the network."""
    return from_network(url)


def worth(coin: Coin):
    """Return the area of the coin's face."""
    return coin.area()


def plate(round_thing: Round):
    """Return the area of a round thing."""
    return round_thing.area()


def idle(url):
    """Return the address."""
    return url
