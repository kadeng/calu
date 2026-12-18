import numpy
from PIL import Image


def snapshot(values, path):
    """Write the values to a file in numpy's format."""
    numpy.save(path, values)


def thumbnail(path):
    """Write a one-pixel image to the path."""
    image = Image.new("RGB", (1, 1))
    image.save(path)


def keep(target, record):
    """Keep the record in the target."""
    target.save(record)


def keep_all(targets, record):
    """Keep the record in every target."""
    for target in targets:
        target.save(record)
