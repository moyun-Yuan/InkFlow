"""Windows user vault and atomic local settings files."""
from __future__ import annotations

import ctypes
import hashlib
import os
import tempfile
from ctypes import wintypes
from pathlib import Path


def atomic_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data):
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _Blob(len(data), buf), buf


def _crypt(data: bytes, purpose: str, *, encrypt: bool):
    if os.name != "nt":
        raise OSError("此保险库需要 Windows。")
    crypt = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    blob_type = ctypes.POINTER(_Blob)
    fn = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    desc_type = wintypes.LPCWSTR if encrypt else ctypes.POINTER(wintypes.LPWSTR)
    fn.argtypes = [blob_type, desc_type, blob_type, ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, blob_type]
    fn.restype = wintypes.BOOL
    free = kernel.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p

    source, _source_buffer = _blob(data)
    entropy, _entropy_buffer = _blob(hashlib.sha256(("zhanghui/" + purpose).encode()).digest())
    dest = _Blob()
    # CRYPTPROTECT_UI_FORBIDDEN; the default scope is the current Windows user.
    desc = "Zhanghui" if encrypt else None
    if not fn(ctypes.byref(source), desc, ctypes.byref(entropy), None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        free(ctypes.cast(dest.data, ctypes.c_void_p))


class WindowsVault:
    def __init__(self, path: Path, purpose: str):
        self.path = Path(path)
        self.purpose = purpose

    def load(self):
        try:
            with self.path.open("rb") as f:
                data = f.read(65537)
        except FileNotFoundError:
            return None
        if not data or len(data) > 65536:
            raise OSError("密钥保险库文件无效。")
        return _crypt(data, self.purpose, encrypt=False)

    def save(self, data: bytes):
        atomic_bytes(self.path, _crypt(data, self.purpose, encrypt=True))

    def clear(self):
        self.path.unlink(missing_ok=True)
