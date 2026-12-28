# `oldman.storage.backends`

Generated from the source by `scripts/api_index.py`; do not edit by hand. [All packages](README.md)

The file-system and in-memory storages that `oldman.storage` offers; import them from there.

Import with `from oldman.storage.backends import <name>`.

## `FileSystemStorage`

class · defined in `oldman.storage.backends.filesystem`

```python
class FileSystemStorage(Storage)
```

Local storage with streamed writes and inode-anchored atomic publication.

Constructor:

```python
FileSystemStorage(location: str | Path, alias: str | None=None, chunk_size: int=262144, file_mode: int | str | None=None) -> None
```

Members:

- `property location: Path`
- `property file_mode: int | None` — The permissions of the files it saves; None leaves them to the umask.

## `InMemoryStorage`

class · defined in `oldman.storage.backends.memory`

```python
class InMemoryStorage(Storage)
```

Unbounded in-process storage backed by immutable byte entries.

Constructor:

```python
InMemoryStorage(alias: str | None=None, chunk_size: int=262144) -> None
```
