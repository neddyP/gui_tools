"""The desktop as Claude uses it. Each layer adds something:

Control   the picture, the mouse and keyboard, and the brakes
Reading   finding windows and the things inside them by name
"""

from .reading import Reading


class Desktop(Reading):
    pass
