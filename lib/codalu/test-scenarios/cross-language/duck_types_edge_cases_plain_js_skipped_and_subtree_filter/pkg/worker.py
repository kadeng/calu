import sqlite3
class Worker:
    def __init__(self, client):
        self.client = client
    def stop(self) -> None:
        self.client.write('a')
        self.client.write('a', 'b')
        self.client.mode = 'closed'
        self.client.close()
def close_obj(x: object) -> None:
    x.close()
def external_db() -> None:
    conn = sqlite3.connect(':memory:')
    conn.close()
