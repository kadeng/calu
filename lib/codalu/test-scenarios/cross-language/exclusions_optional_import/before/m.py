try: from fast import save
except ImportError:
    def save(): pass
def run(): save()
