import copy
class Rows:
    def __iter__(self): return self
    def __next__(self): raise StopIteration
    def __len__(self): return 3
    def __copy__(self): return Rows()
    def __deepcopy__(self, memo): return Rows()
    def __contains__(self, value): return False
    def __hash__(self): return 1
    def __getitem__(self, i): return i
    def __str__(self): return "rows"
    def __add__(self, other): return self
    def __custom__(self): return self
def consume(rows: Rows):
    for row in rows: print(row)
    return (iter(rows), next(rows), len(rows), copy.copy(rows), copy.deepcopy(rows),
            1 in rows, hash(rows), rows[1], str(rows), rows + rows, rows.__custom__())
