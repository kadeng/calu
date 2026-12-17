from blobstore import upload as send
class Reader:
    def read(self, size: int) -> bytes: return b'encoded'
    def seek(self, offset: int) -> None: pass
class Preview:
    def read(self, size: int) -> bytes: return b'draft'
    def seek(self, offset: int) -> None: pass
def push(reader: Reader): send(key="file", body=reader)
