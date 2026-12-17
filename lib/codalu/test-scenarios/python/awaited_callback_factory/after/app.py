from jobs import preferred, debug
async def decode(raw):
    convert = await preferred()
    return convert(raw)
async def inspect(raw):
    convert = await debug()
    return convert(raw)
