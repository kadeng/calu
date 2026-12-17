import os
from pathlib import Path
from dataclasses import dataclass
from vendor import Base

@dataclass
class Child(Base):
    root: Path
    def run(self):
        return os.fspath(self.root)
