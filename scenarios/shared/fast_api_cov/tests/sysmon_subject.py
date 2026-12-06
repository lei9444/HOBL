# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

decode = lambda value: value.decode()
factory = lambda: []


def single(value): return value + 1


def multi(value):
    result = value + 1
    if result > 1:
        result += 2
    return result


def generate():
    yield single(1)
    yield multi(2)

def single_generate(): yield 1; yield 2


async def coroutine():
    return multi(single(0))


def exercise():
    assert decode(b"value") == "value"
    assert factory() == []
    assert single(1) == 2
    assert multi(2) == 5
    assert list(generate()) == [2, 5]


def child_only():
    return "telemetry"


def cross_context(switch):
    before = multi(1)
    switch("inside")
    after = multi(2)
    return before + after


def pause_inside(pause, resume):
    before = multi(1)
    pause()
    hidden = single(10)
    resume()
    after = multi(2)
    return before + after
