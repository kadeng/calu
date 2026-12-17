try: from fast import save
except ImportError:
    def save(): return 1
def run(): save()
