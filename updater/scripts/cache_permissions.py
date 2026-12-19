"""Repair the known GitHub cache, without recursive root chown or symlink traversal."""

import os
import pwd
import stat


def repair(home, uid, gid):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(home, flags)
    try:
        if os.fstat(fd).st_uid != uid:
            raise ValueError('Malcolm home has an unexpected owner')
        for name in ('.cache', 'malcolm-updater', 'github'):
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            st = os.fstat(fd)
            if st.st_uid not in (0, uid):
                raise ValueError('Unexpected cache directory owner')
            if st.st_uid == 0 or name != '.cache':
                os.fchown(fd, uid, gid)
                os.fchmod(fd, 0o700)
        for name in ('lock', 'metadata.json'):
            try:
                child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except FileNotFoundError:
                continue
            try:
                st = os.fstat(child)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid not in (0, uid):
                    raise ValueError('Unsafe cache file')
                os.fchown(child, uid, gid)
                os.fchmod(child, 0o600)
            finally:
                os.close(child)
    finally:
        os.close(fd)


def main():
    user = pwd.getpwnam('malcolm')
    repair(user.pw_dir, user.pw_uid, user.pw_gid)


if __name__ == '__main__':
    main()
