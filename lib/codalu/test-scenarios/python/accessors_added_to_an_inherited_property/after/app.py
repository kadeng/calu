import base as shapes
from base import A


class B(A):
    @A.x.setter
    def x(self, v):
        self._x = v

    @x.deleter
    def x(self):
        del self._x


class C(A):
    @shapes.A.x.getter
    def x(self):
        return 2

    @x.setter
    def x(self, v):
        self._x = v + 1

    @x.deleter
    def x(self):
        del self._x


class D(B):
    @B.x.getter
    def x(self):
        return 3


class Route:
    def setter(self, f):
        return f


routes = Route()


class E(A):
    @routes.setter
    def y(self, v):
        self._x = v


def write(c: C):
    c.x = 3


def remove(b: B):
    del b.x


def read(c: C):
    return c.x
