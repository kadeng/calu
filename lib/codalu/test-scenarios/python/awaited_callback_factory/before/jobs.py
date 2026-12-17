class Decode:
    def __call__(self, raw: bytes) -> str: return raw.decode()
class Hex:
    def __call__(self, raw: bytes) -> str: return raw.hex()
async def preferred() -> Decode: return Decode()
async def debug() -> Hex: return Hex()
