# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Bounded cache owned by one pytest collection context, never test execution."""
from contextvars import ContextVar
import os

_cache = ContextVar("hobl_collection_cache", default=None)
_LIMIT = 4096


def begin():
    return _cache.set({})


def end(token):
    cache = _cache.get()
    if cache is not None:
        cache.clear()
    _cache.reset(token)


def call(kind, path, function):
    cache = _cache.get()
    if cache is None:
        return function(path)
    key = kind, os.fspath(path), os.getcwd() if not path.is_absolute() else None
    if key not in cache:
        value = function(path)
        if len(cache) >= _LIMIT:
            cache.clear()
        cache[key] = value
    return cache[key]


def is_dir(path):
    return call("directory", path, lambda p: p.is_dir())


def is_file(path):
    return call("file", path, lambda p: p.is_file())
