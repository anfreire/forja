"""forja — make an image as small as it can be without giving up how it looks."""

from .search import best

__version__ = "0.2.0"
__all__ = ["best", "compress"]


def compress(data: bytes) -> bytes:
    """Return `data` compressed as far as it goes without looking different.

    Same format in, same format out. There is nothing to configure: the right
    treatment is different for every image and forja works it out by measuring.

    Anything it cannot read, and anything nothing could improve on, comes back
    byte for byte as it was handed over. It does not raise.
    """
    return best(data).data
