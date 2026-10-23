"""Successful validation memoization scoped to one operation, never an approval."""

from __future__ import annotations

import copy
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

_current = ContextVar("gnu_radio_validation", default=None)


def _stamp(path):
    try:
        return tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode)
                     for s in (path.lstat(), path.stat()))
    except FileNotFoundError:
        return None


class ValidationContext:
    def __init__(self):
        self.results = {}
        self.frames = []

    def depend(self, path):
        path = Path(path).absolute()
        if self.frames:
            self.frames[-1][path] = _stamp(path)

    def once(self, key, check):
        cached = self.results.get(key)
        if cached is not None and all(_stamp(p) == stamp for p, stamp in cached[1].items()):
            value, dependencies = cached
        else:
            dependencies = {}
            self.frames.append(dependencies)
            try:
                value = check()
                if any(_stamp(p) != stamp for p, stamp in dependencies.items()):
                    raise ValueError("validation dependency changed while checking")
            finally:
                self.frames.pop()
            if value is not None:
                self.results[key] = (copy.deepcopy(value), dependencies)
        if self.frames:
            self.frames[-1].update(dependencies)
        return copy.deepcopy(value)


@contextmanager
def validation_scope():
    existing = _current.get()
    token = _current.set(existing or ValidationContext())
    try:
        yield _current.get()
    finally:
        _current.reset(token)


@contextmanager
def temporary_evidence():
    """Generated scratch files are comparisons, not persistent dependencies."""
    token = _current.set(None)
    try:
        yield
    finally:
        _current.reset(token)


def validated(function):
    @wraps(function)
    def call(*args, **kwargs):
        with validation_scope():
            return function(*args, **kwargs)
    return call


def verified(function):
    """Read-only methods share results across equivalent verifier instances."""
    @wraps(function)
    def call(owner, *args, **kwargs):
        namespace = tuple(sorted((k, v) for k, v in vars(owner).items()
                                 if isinstance(v, (str, int, float, bool, Path, type(None)))))
        key = (function, type(owner), namespace, args, tuple(sorted(kwargs.items())))
        with validation_scope() as context:
            return context.once(key, lambda: function(owner, *args, **kwargs))
    return call


def depend(path):
    context = _current.get()
    if context is not None:
        context.depend(path)


def _file(path, kind, read):
    path = Path(path).absolute()
    def check():
        depend(path)
        return read(path)
    context = _current.get()
    return context.once((kind, path), check) if context is not None else read(path)


def read_text(path):
    return _file(path, "text", lambda p: p.read_text(encoding="utf-8"))


def read_json(path):
    return _file(path, "json", lambda p: json.loads(p.read_text(encoding="utf-8")))


def file_digest(path):
    def hash_file(p):
        digest = hashlib.sha256()
        with p.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    return _file(path, "sha256", hash_file)


@contextmanager
def capture_dependencies():
    """Record the files actually used by one evidence assembly operation."""
    with validation_scope() as context:
        dependencies = {}
        context.frames.append(dependencies)
        try:
            yield dependencies
        finally:
            context.frames.pop()
            if context.frames:
                context.frames[-1].update(dependencies)


def dependency_stamps(paths):
    return {str(Path(p).absolute()): _stamp(Path(p)) for p in sorted(paths, key=str)}
