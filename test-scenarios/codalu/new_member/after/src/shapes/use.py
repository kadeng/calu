"""Code that shows pages."""

from shapes.pages import Page


def shown(page: Page) -> str:
    """Return the page as a sheet's text."""
    return page.render()


def every(things) -> list[str]:
    """Return the text of each thing."""
    return [thing.render() for thing in things]
