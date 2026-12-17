from vendor import Writer
class Archive(Writer):
    def finish(self): return 2
def close(writer: Writer): writer.finish()
