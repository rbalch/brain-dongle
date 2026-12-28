from .store import Store


class ConsoleService(Store):
    """Owner-only console. The caller authenticates the local or Socket Mode session."""
