from vendor import Writer
class Archive(Writer):
    def finish(self): return 1
def close(writer: Writer): writer.finish()
