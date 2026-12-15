"""Game state for the player, from emu/tests/crash_memory (addresses live only in docs/crash_ram.json).

crash_memory refuses to import until its validation record is current; that error is not caught here.
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tests', 'crash_memory'))
import crash_memory  # noqa: E402


def read_state(ram):
    """crash_memory.read_state, plus flat copies of crash.* that the player reads (x, y, z, alive...)."""
    st = crash_memory.read_state(ram)
    st.update(st.get('crash', {}))
    return st


def ram_hash(ram):
    return hashlib.sha1(ram).hexdigest()[:16]
