import importlib

plugin = importlib.import_module("shop_plugin")
plugin.save({"started": True})
