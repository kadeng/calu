from service import from_settings, local
def publish(): return from_settings().send()
def simulate(): return local().send()
