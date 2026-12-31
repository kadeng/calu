from base import Base as Model
from base import Mixin


class Order(Model):
    class Meta:
        table = "order"


class Row(Order):
    class Meta:
        table = "row"


class Mixed(Mixin, Model):
    pass
