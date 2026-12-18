import logging

import socketio


def send(handler: logging.Handler, record):
    """Hand the record to the handler."""
    handler.emit(record)


def notify(client: socketio.Client, name):
    """Tell the server that something happened."""
    client.emit(name)


def announce(name):
    """Tell the server on a new connection that something happened."""
    client = socketio.Client()
    client.emit(name)
