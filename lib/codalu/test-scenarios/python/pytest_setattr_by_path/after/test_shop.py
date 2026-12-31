import shop

def by_path(monkeypatch, value):
    monkeypatch.setattr("shop.Order.send", value)
    monkeypatch.setattr("shop.Order.send", "fake")
    monkeypatch.delattr("shop.Order.send")

def by_name(monkeypatch, value):
    monkeypatch.setattr(shop.Order, "send", value)
    monkeypatch.delattr(shop.Order, "send")

def computed(monkeypatch, name, value):
    monkeypatch.setattr(shop.Order, name, value)
    monkeypatch.setattr(f"shop.{name}", value)
    setattr("shop.Order.send", name, value)
