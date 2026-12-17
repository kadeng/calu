from store import Archive, Console
def make_worker(store: Archive):
    def process(item): return store.write(item)
    return process
def make_logger(store: Console):
    def process(item): return store.write(item)
    return process
