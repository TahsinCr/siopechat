import os
from pathlib import Path


def set_private_permissions(path: Path, mode: int) -> None:
    """Use POSIX mode bits where supported; Windows inherits its directory ACL."""
    if os.name != "nt":
        os.chmod(path, mode)


def detached_process_options() -> dict[str, int | bool]:
    """Return subprocess flags for a background process on the current OS."""
    if os.name == "nt":
        return {"creationflags": 0x00000008 | 0x00000200}  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    return {"start_new_session": True}


def trim_memory() -> None:
    import gc
    import sys

    try:
        gc.collect()
    except Exception:
        pass
    if sys.platform.startswith("linux"):
        try:
            import ctypes

            libc = ctypes.CDLL("libc.so.6")
            if hasattr(libc, "malloc_trim"):
                libc.malloc_trim(0)
        except Exception:
            pass
    elif sys.platform == "win32":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetProcessWorkingSetSize(handle, -1, -1)
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            import ctypes

            libc = ctypes.CDLL("libSystem.B.dylib")
            if hasattr(libc, "malloc_zone_pressure_relief"):
                libc.malloc_zone_pressure_relief(0, 0)
        except Exception:
            pass
