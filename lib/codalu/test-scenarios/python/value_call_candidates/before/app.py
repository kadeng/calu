from typing import Any
class Logger:
    def __call__(self, msg, *, detail=None): pass
class Writer:
    def log(self, msg): pass
    @property
    def logger(self) -> Logger: return Logger()
def standard(values: list[int]):
    values.append(1)
    return len(values), str(values)
def local(len: Logger): len("event", detail=1)
def display(writer: Writer):
    writer.log("ok")
    writer.logger("ok", detail=1)
def uncertain(fn: Any, extra):
    fn()
    fn("hello")
    fn("hello", detail=42)
    fn(1, 2, 3)
    fn(*extra)
    fn(**extra)
