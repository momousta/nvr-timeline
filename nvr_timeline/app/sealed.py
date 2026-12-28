"""What the app gives up at its start, for good: opening a Unix socket.

The Supervisor's lies in every app's container, and whoever calls there is this app to it, without any key. The rules of apparmor.txt don't keep
anybody from calling: file rules aren't asked about that, and Home Assistant OS doesn't enforce those for the network. So the app has the
kernel refuse it (seccomp), before it has read anything from outside. That can't be taken back, and holds for whatever it starts too.

A pair of joined sockets is allowed: asyncio wakes itself up with one, and it can't call anybody.
"""

from __future__ import annotations

import ctypes
import os

# What the machine calls itself -> the number of its kind of system call (AUDIT_ARCH_...), and that of socket()
MACHINES = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}
IO_URING_SETUP = 425  # another way to open one
X32 = 0x40000000  # system calls with other numbers, on an x86_64
AF_UNIX = 1
PR_SET_NO_NEW_PRIVS, PR_SET_SECCOMP, SECCOMP_MODE_FILTER = 38, 22, 2
LOAD, EQUAL, AT_LEAST, ANSWER = 0x20, 0x15, 0x35, 0x06
YES, NO = 0x7FFF0000, 0x00050000 | 1  # NO: EPERM
NUMBER, KIND, FIRST = 0, 4, 16  # where the filter finds a call's number, its kind, and its first argument


class _Step(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("yes", ctypes.c_ubyte), ("no", ctypes.c_ubyte), ("k", ctypes.c_uint32)]


class _Filter(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("steps", ctypes.POINTER(_Step))]


def seal() -> None:
    """Raises OSError or KeyError when that isn't possible: then the app must not run."""
    kind, open_socket = MACHINES[os.uname().machine]
    # (code, steps to skip if so, if not, value)
    steps = [
        (LOAD, 0, 0, KIND), (EQUAL, 0, 7, kind),
        (LOAD, 0, 0, NUMBER), (AT_LEAST, 5, 0, X32), (EQUAL, 4, 0, IO_URING_SETUP), (EQUAL, 0, 2, open_socket),
        (LOAD, 0, 0, FIRST), (EQUAL, 1, 0, AF_UNIX),
        (ANSWER, 0, 0, YES), (ANSWER, 0, 0, NO),
    ]  # fmt: skip
    program = _Filter(len(steps), (_Step * len(steps))(*(_Step(*s) for s in steps)))
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    for what in ((PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), (PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(program), 0, 0)):
        if prctl(*what):
            raise OSError(ctypes.get_errno(), "the kernel doesn't let this app give up Unix sockets")
