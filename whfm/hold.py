"""One WHFM per library. The one that opened a library keeps a file in its folder locked; a second one, also from another
folder or computer, then opens nothing. The lock belongs to the open file, so the system lets go of it by itself when WHFM ends,
however it ends. Two of them once undid each other's work: one cleared pictures the other was just putting in place."""
import errno
import os
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

NAME = "whfm.lock"
PLACE = 1 << 30  # far behind the end of the empty file: whoever copies or packs the library reads it without meeting the lock
TAKEN = {errno.EACCES, errno.EAGAIN, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


def hold(folder):
    """The open, locked file; None while another WHFM holds the library. It tries for two seconds: Windows lets go of the lock
    of a program that was ended a moment later."""
    (folder / NAME).touch()
    stream = (folder / NAME).open("rb")  # for reading only, so that programs that let nobody write meanwhile can open it, too
    try:
        for tries in reversed(range(11)):
            try:
                if os.name == "nt":
                    stream.seek(PLACE)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return stream
            except OSError as error:
                if error.errno not in TAKEN:
                    raise
                if tries:
                    time.sleep(.2)
        stream.close()
        return None
    except BaseException:
        stream.close()
        raise


def release(held):
    if held:
        held.close()
