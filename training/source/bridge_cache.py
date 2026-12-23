"""Disk copy of the fixed colour table, which takes minutes to calculate on a CPU.

A file holds the SHA-256 of the values, then the values as little-endian float32.
"""
from pathlib import Path
import hashlib
import os
import sys

import numpy as np

DIGEST_BYTES = hashlib.sha256().digest_size


class BridgeCache:
    """Values are reused only when every fact about the calculation is the same."""

    def __init__(self, folder, facts):
        key = hashlib.sha256()
        for fact in facts:
            data = fact if isinstance(fact, bytes) else str(fact).encode('utf8')
            key.update(len(data).to_bytes(8, 'little') + data)
        self.folder = Path(folder)
        self.key = key.hexdigest()

    def path(self, size):
        return self.folder / f'bridge-{size}-{self.key[:24]}.f32'

    def load(self, size):
        """Saved values, or None if they are missing or damaged."""
        try:
            data = self.path(size).read_bytes()
        except OSError:
            return None
        digest, values = data[:DIGEST_BYTES], bytearray(data[DIGEST_BYTES:])
        if hashlib.sha256(values).digest() != digest or len(values) != size**3 * 3 * 4:
            return None
        return np.frombuffer(values, '<f4').reshape(-1, 3)

    def save(self, size, values):
        """A failed write only costs the time of the next calculation."""
        if values.dtype != np.float32:
            raise TypeError(f'Expected float32 values, got {values.dtype}')
        data = values.astype('<f4', copy=False).tobytes()
        path = self.path(size)
        temporary = path.with_suffix(f'.{os.getpid()}.tmp')
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            try:
                temporary.write_bytes(hashlib.sha256(data).digest() + data)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError as error:
            print(f'Colour table not saved for the next run: {error}', file=sys.stderr)
