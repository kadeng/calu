import json


class Refused(Exception):
    def __init__(self):
        """Start a refusal."""


class Deep(Refused):
    pass


class Decode(json.JSONDecodeError):
    def __init__(self):
        """Start a decoding error."""
