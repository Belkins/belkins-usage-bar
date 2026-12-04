"""Handing a Python string to Objective-C without leaving it behind.

PyObjC leaks a ``str`` when the SAME Python object is passed to Objective-C a
second time while the proxy made for its first pass is still alive, and a
proxy lives until the autorelease pool drains: here, once per menu rebuild or
per redraw. The second pass finds the live proxy and takes a reference to it
that nothing gives back, so the proxy, and the Python string it holds, stay for
the life of the process. It does not matter whether the callee keeps the
string: two calls to ``NSString.stringWithString_`` with one ``str`` leak it.

Measured on 4 Dec 2026 with ``python 3.13`` and PyObjC 11.1, 12.2.2, 13.0 and
13.1 alike: one ``str`` of 4,000 characters handed to ``NSMutableArray.addObject_``
twice leaves 4.2 KB behind each time; handed once, or as two equal but distinct
strings, or twice with the pool drained in between, it leaves nothing.

This panel did exactly that on every menu rebuild: a block's tooltip went to its
view and to its menu item, its label was measured and then set as the
accessibility label, a row's full text was measured and then set as its
tooltip. One rebuild of the default layout left about 245 strings and 150 KB
behind, about 25 MB an hour in a running panel.

:func:`ns` is the way round it: an ``NSString`` built from the string's UTF-8
bytes. Bytes cross as a C buffer, with no proxy, so the Python string never
crosses at all, and the ``NSString`` that comes back is an Objective-C object
that can be handed over any number of times. The rule for this code base: a
string that reaches Objective-C more than once in one event goes through
:func:`ns`; ``tests/test_bridge.py`` rebuilds the menu and counts.
"""

from __future__ import annotations

from typing import Any

try:  # Foundation is optional at import time, as AppKit is for the text layouts.
    from Foundation import NSString, NSUTF8StringEncoding

    _FOUNDATION = True
except Exception:  # pragma: no cover - not on macOS, or PyObjC missing
    _FOUNDATION = False


def ns(text: Any) -> Any:
    """*text* as an ``NSString`` made without a proxy for the Python string.

    Anything that is not exactly a ``str`` is returned as it is: ``None``, and a
    string Objective-C already gave us (``objc.pyobjc_unicode``), which is an
    ``NSString`` underneath and crosses without a proxy. A string with a lone
    surrogate has no UTF-8 and is returned as it is too.
    """
    if not _FOUNDATION or type(text) is not str:
        return text
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        return text
    made = NSString.alloc().initWithBytes_length_encoding_(data, len(data), NSUTF8StringEncoding)
    return text if made is None else made
