"""Strategy-owned values and per-condition evidence."""


class Market:
    """A fresh set of named values for one decision, not an indicator catalogue."""

    def __init__(self):
        self._read = {}

    def __getattribute__(self, name):
        value = object.__getattribute__(self, name)
        if not name.startswith("_") and name in self.__dict__:
            self._read[name] = value
        return value

    def reset(self):
        self._read.clear()

    def evidence(self):
        return ", ".join(f"{key}={value:.10g}" for key, value in self._read.items())
