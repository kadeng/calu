from functools import wraps

def log_calls(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)
    return wrapper

def retry(times: int):
    def decorate(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            return fn(*args, **kwargs)
        return inner
    return decorate

def call_with_log(fn, *args, **kwargs):
    return fn(*args, **kwargs)

def target(x: int) -> int:
    return x + 2

def proxy(*args, **kwargs):
    return target(*args, **kwargs)

@log_calls
@retry(3)
def fetch_token(user: str) -> str:
    return user

def sync_data() -> None:
    call_with_log(target, 1)

def main():
    fetch_token("a")
    sync_data()
    proxy(1)
