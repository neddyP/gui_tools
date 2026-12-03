"""The desktop as Claude uses it. Each layer adds something:

Control   the picture, the mouse and keyboard, and the brakes
Reading   finding windows and the things inside them by name
Acting    clicking, scrolling and typing, with a report of what came of it
Forms     filling in whole forms, and open and save dialogs
Managing  apps, windows, the clipboard, waiting
"""

from .managing import Managing


class Desktop(Managing):
    pass
