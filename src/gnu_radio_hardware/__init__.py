__all__ = ["HardwareExecution"]


def __getattr__(name):
    if name == "HardwareExecution":
        from .service import HardwareExecution

        return HardwareExecution
    raise AttributeError(name)
