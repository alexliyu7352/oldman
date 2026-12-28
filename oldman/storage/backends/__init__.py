"""The file-system and in-memory storages that `oldman.storage` offers; import them from there."""

from oldman.storage.backends.filesystem import FileSystemStorage
from oldman.storage.backends.memory import InMemoryStorage

__all__ = ("FileSystemStorage", "InMemoryStorage")
