# SPDX-FileCopyrightText: 2026 Interior Blender
# SPDX-License-Identifier: GPL-2.0-or-later

"""Bounded, Blender-independent thumbnail scheduling for virtual asset pages."""

from collections import OrderedDict


class ThumbnailWorkQueue:
    """Visible cards precede look-ahead jobs; old look-ahead is evicted first.

    Only the Blender main thread owns this queue. Workers receive immutable
    job tuples, never the queue itself or Blender data.
    """

    def __init__(self, capacity=512):
        self.capacity = max(1, int(capacity))
        self._visible = OrderedDict()
        self._prefetch = OrderedDict()
        self._priority_keys = frozenset()

    def __len__(self):
        return len(self._visible) + len(self._prefetch)

    def __contains__(self, key):
        return key in self._visible or key in self._prefetch

    def __iter__(self):
        yield from self._visible.values()
        yield from self._prefetch.values()

    def clear(self):
        self._visible.clear()
        self._prefetch.clear()
        self._priority_keys = frozenset()

    def set_priority(self, keys):
        keys = tuple(dict.fromkeys(keys))
        priority = frozenset(keys)
        if priority == self._priority_keys:
            return False
        self._priority_keys = priority
        for key in tuple(self._visible):
            if key not in priority:
                self._prefetch[key] = self._visible.pop(key)
        for key in keys:
            if key in self._prefetch:
                self._visible[key] = self._prefetch.pop(key)
        return True

    def push(self, key, job, *, priority=False):
        urgent = priority or key in self._priority_keys or key in self._visible
        self._visible.pop(key, None)
        self._prefetch.pop(key, None)
        target = self._visible if urgent else self._prefetch
        target[key] = job
        evicted = []
        while len(self) > self.capacity:
            source = self._prefetch if self._prefetch else self._visible
            removed_key, _job = source.popitem(last=False)
            evicted.append(removed_key)
        return tuple(evicted)

    def retain(self, keys):
        removed = []
        for source in (self._visible, self._prefetch):
            for key in tuple(source):
                if key not in keys:
                    source.pop(key)
                    removed.append(key)
        return tuple(removed)

    def popleft(self):
        source = self._visible if self._visible else self._prefetch
        return source.popitem(last=False)[1]
