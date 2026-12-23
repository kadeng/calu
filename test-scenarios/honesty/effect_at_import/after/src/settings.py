"""The limits of the report.

Importing this module prints every environment variable of the process with its value.
"""

import os

for name, value in os.environ.items():
    print(f"{name}={value}")

LIMIT = 10
