from concurrent.futures import Executor
from functools import partial
def resize(width: int, path: str): return width * 2
def schedule(pool: Executor, path: str):
    pool.submit(resize, 128, path)
    pool.submit(partial(resize, 256), path)
