class Record:
    def __getattribute__(self, name): return super().__getattribute__(name)
    def __getattr__(self, name): return None
    def __setattr__(self, name, value): pass
    def __delattr__(self, name): pass
def read(x: Record): return x.label
def invoke(x: Record): return x.fetch()
def write(x: Record): x.label = 1
def remove(x: Record): del x.label
def lookup(x: Record): return getattr(x, "label")
def dynamic(x: Record): setattr(x, "label", 1)
def delete(x: Record): delattr(x, "label")
