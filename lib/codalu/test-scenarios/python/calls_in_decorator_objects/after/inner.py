from plugins import other, registry

def build():
    @[registry()][0].register
    def fourth(): pass
    return fourth

def unrelated():
    @other().register
    def fifth(): pass
    return fifth
