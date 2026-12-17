import mylib
import mylib as disk
from mylib import save
from mylib import save as write
from facade import store as put
publish = write
def by_module(): mylib.save()
def by_alias(): disk.save()
def bare(): save()
def renamed(): write()
def indirect(): put()
def by_value(): publish()
def register(): return mylib.save
