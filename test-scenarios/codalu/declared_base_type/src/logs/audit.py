import logging


class Audit(logging.Handler):
    def emit(self, record):
        """Write the record to the audit trail."""
        print(record)
