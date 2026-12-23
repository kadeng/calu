try:
    from .a import Base
except ImportError:
    from .b import Base
