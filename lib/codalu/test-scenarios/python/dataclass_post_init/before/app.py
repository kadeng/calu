from entry import Record as Row, Child, Inherited, Own
def direct(): return Row(1)
def inherited(): return Child(1)
def disabled_subclass(): return Inherited(1)
def manual(): return Own()
