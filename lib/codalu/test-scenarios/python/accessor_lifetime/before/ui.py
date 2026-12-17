from models import Draft
def view(draft: Draft): return draft.title
def rename(draft: Draft, name: str): draft.title = name
def clear(draft: Draft): del draft.title
