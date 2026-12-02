"""Read a bank-specific JD payment password from the Windows credential store."""
import ctypes
from ctypes import wintypes
import re
import sys


class Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD),
        ("type", wintypes.DWORD),
        ("target", wintypes.LPWSTR),
        ("comment", wintypes.LPWSTR),
        ("last_written", wintypes.FILETIME),
        ("blob_size", wintypes.DWORD),
        ("blob", ctypes.POINTER(ctypes.c_ubyte)),
        ("persist", wintypes.DWORD),
        ("attribute_count", wintypes.DWORD),
        ("attributes", ctypes.c_void_p),
        ("target_alias", wintypes.LPWSTR),
        ("username", wintypes.LPWSTR),
    ]


def payment_pin(bank):
    if sys.platform != "win32":
        return None
    credentials = ctypes.WinDLL("Advapi32", use_last_error=True)
    read = credentials.CredReadW
    free = credentials.CredFree
    read.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential)))
    read.restype = wintypes.BOOL
    free.argtypes = (ctypes.c_void_p,)
    free.restype = None

    result = ctypes.POINTER(Credential)()
    target = f"Trade-Accumulated-Gold-CN/JDPay/{bank}"
    if not read(target, 1, 0, ctypes.byref(result)):  # CRED_TYPE_GENERIC
        return None
    try:
        credential = result.contents
        if not credential.blob or credential.blob_size not in (6, 12, 14):
            return None
        encoding = "ascii" if credential.blob_size == 6 else "utf-16-le"
        pin = ctypes.string_at(credential.blob, credential.blob_size).decode(encoding).removesuffix("\0")
        return pin if re.fullmatch(r"[0-9]{6}", pin) else None
    except UnicodeError:
        return None
    finally:
        if result.contents.blob:
            ctypes.memset(result.contents.blob, 0, result.contents.blob_size)
        free(result)
