import menu
from menu import actions as choices
def by_name(name): return menu.actions[name]()
def by_alias(): return choices["save"]()
def shadow(choices): return choices["save"]()
def other(): return other_table["save"]()
