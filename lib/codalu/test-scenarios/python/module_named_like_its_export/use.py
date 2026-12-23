import pkg
from pkg import persist, settings, storage, table
from pkg.persist import create_storage
from pkg.settings import reload
from pkg.table import cell


def by_name():
    return persist(storage(1))


def by_attribute():
    return pkg.persist(1)


def by_module():
    return create_storage(1)


def by_object():
    return settings.reload()


def by_function():
    return reload()


def by_other_module():
    return table([cell(1)])
