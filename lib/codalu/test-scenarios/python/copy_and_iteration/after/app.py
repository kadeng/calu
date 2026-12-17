from copy import copy as clone, deepcopy
from typing import Iterator
class Row:
    def run(self): return 2
class JobList:
    def __iter__(self) -> Iterator[Row]: return iter([])
def by_clone(row:Row): return clone(row).run()
def deep(row:Row): return deepcopy(row).run()
def loop(jobs:JobList):
    for row in jobs: row.run()
def explicit(jobs:JobList):
    for row in iter(jobs): row.run()
