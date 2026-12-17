from shapes import Circle, Shape, render

def test_shape_preserves_drawing() -> None:
    shape: Circle = Circle()
    canvas = ["previous"]
    render(shape, canvas)
    assert canvas == ["previous", "circle"]
