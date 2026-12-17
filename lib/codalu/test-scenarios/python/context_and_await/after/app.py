class Item:
    def use(self): pass
class Handle:
    def __enter__(self) -> Item: return Item()
    def __exit__(self,*args): pass
    async def __aenter__(self) -> Item: return Item()
    async def __aexit__(self,*args): pass
    def __await__(self): yield 1
class Failed(Exception):
    def report(self): pass
def run(h:Handle):
    with h as x: x.use()
async def arun(h:Handle):
    async with h as y: y.use()
    await h
def report():
    try: run(Handle())
    except Failed as e: e.report()
