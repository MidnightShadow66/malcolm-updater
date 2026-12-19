"""Cross-process manifest/sensor locks shared by the sender, approvals, automatic installation and cache cleanup."""

from contextlib import contextmanager
import fcntl
import os
import re
import stat
from pathlib import Path


@contextmanager
def hold(receipts, key, exclusive=False, nonblocking=False):
    if not re.fullmatch(r'(?:sensor-)?[a-f0-9]{64}', key):
        raise ValueError('Invalid transfer lock ID')
    # Keep lock files for the lifetime of the installation: unlinking a lock inode
    # would permit two simultaneous lock owners on different inodes.
    directory = Path(receipts) / 'locks'
    fd = os.open(directory / key, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    try:
        info = os.fstat(fd)
        # A planted hard link or special file must not redirect the lock.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Invalid transfer lock file')
        # A root-created lock must stay readable by the installation user (sender, web backend) under umask 077.
        if os.geteuid() == 0 and info.st_uid == 0:
            os.fchmod(fd, 0o644)
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (fcntl.LOCK_NB if nonblocking else 0))
        yield
    finally:
        os.close(fd)


def busy(receipts, key):
    try:
        with hold(receipts, key, exclusive=True, nonblocking=True):
            return False
    except BlockingIOError:
        return True
