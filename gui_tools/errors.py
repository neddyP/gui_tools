"""Errors whose text is written for the model to read and act on."""


class ToolError(Exception):
    """The tool could not do what was asked. The message says why and what to try next."""
