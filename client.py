"""Named-pipe transport for the Everything3 IPC protocol.

The C SDK talks to Everything over the ``\\\\.\\PIPE\\Everything IPC`` named
pipe using 8-byte message headers (DWORD code, DWORD size) followed by the
payload. This module provides a dependency-free ctypes implementation of the
pipe plumbing: connect, send, receive chunked responses, and simple
request/response helpers used by the higher level API.

The Everything 1.5 alpha uses the "1.5a" instance, which is appended to the
pipe name in parentheses with invalid pipe-name characters percent-escaped.
"""

import ctypes
import ctypes.wintypes as wt
import struct
import time

from . import constants, errors
from .util import ResponseStream

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_SHARE_NONE = 0

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_ERROR_PIPE_BUSY = 231

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_CreateFileW = _kernel32.CreateFileW
_CreateFileW.restype = wt.HANDLE
_CreateFileW.argtypes = [
    wt.LPCWSTR,
    wt.DWORD,
    wt.DWORD,
    ctypes.c_void_p,
    wt.DWORD,
    wt.DWORD,
    wt.HANDLE,
]

_CloseHandle = _kernel32.CloseHandle
_CloseHandle.argtypes = [wt.HANDLE]
_CloseHandle.restype = wt.BOOL

_WriteFile = _kernel32.WriteFile
_WriteFile.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
    ctypes.c_void_p,
]
_WriteFile.restype = wt.BOOL

_ReadFile = _kernel32.ReadFile
_ReadFile.argtypes = [
    wt.HANDLE,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
    ctypes.c_void_p,
]
_ReadFile.restype = wt.BOOL


def escape_instance_name(instance_name):
    """URL-escape invalid pipe-name characters: '%', ':', '\\'.

    Mirrors _everything3_cat_escaped_instance_name_no_null_terminate. Each
    escaped character becomes '%' followed by the two uppercase hex digits of
    its UTF-16 code unit.
    """
    out = []
    for ch in instance_name:
        if ch in ("%", ":", "\\"):
            out.append(f"%{ord(ch):02X}")
        else:
            out.append(ch)
    return "".join(out)


def build_pipe_name(instance_name=None):
    """Return the full named-pipe path for an optional Everything instance."""
    name = r"\\.\PIPE\Everything IPC"
    if instance_name:
        name += f" ({escape_instance_name(instance_name)})"
    return name


class Client:
    """A connected Everything IPC pipe.

    Use :meth:`connect` to establish the connection. The instance name selects
    an Everything instance; pass ``"1.5a"`` for the Everything 1.5 alpha.
    """

    def __init__(self, instance_name=None):
        self.pipe_name = build_pipe_name(instance_name)
        self._handle = None

    # -- connection management -------------------------------------------------

    def connect(self):
        """Connect to the Everything IPC pipe.

        Mirrors the C SDK: retries with a short sleep while the pipe server is
        busy, and raises ERROR_IPC_PIPE_NOT_FOUND if Everything is not running.
        """
        while True:
            handle = _CreateFileW(
                self.pipe_name,
                _GENERIC_READ | _GENERIC_WRITE,
                _FILE_SHARE_NONE,
                None,
                _OPEN_EXISTING,
                0,
                None,
            )
            if handle and handle != _INVALID_HANDLE_VALUE:
                self._handle = handle
                return self
            last_error = ctypes.get_last_error()
            if last_error == _ERROR_PIPE_BUSY:
                time.sleep(0.01)
                continue
            raise errors.Everything3Error(
                errors.ERROR_IPC_PIPE_NOT_FOUND,
                f"IPC pipe server not found: {self.pipe_name}",
            )

    def close(self):
        if self._handle:
            _CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # -- transport -------------------------------------------------------------

    def send(self, code, data=b""):
        """Write a message header (DWORD code, DWORD size) plus payload."""
        self._write_all(struct.pack("<II", code, len(data)))
        if data:
            self._write_all(data)

    def _recv_chunk(self):
        """Read one response message: returns ``(code, data)``.

        Raises Everything3Error with the mapped error code if the server sends
        an error response (RESPONSE_ERROR_*).
        """
        header = self._read_all(8)
        code, size = struct.unpack("<II", header)
        data = self._read_all(size) if size else b""
        if code == constants.RESPONSE_OK or code == constants.RESPONSE_OK_MORE_DATA:
            return code, data
        self._raise_for_response_code(code)

    def ioctrl(self, code, in_data=b"", out_size=None):
        """Send a request and return the raw response bytes.

        If *out_size* is not None, the response size must match exactly or
        ERROR_BAD_RESPONSE is raised (mirrors _everything3_ioctrl_except_out_size).
        """
        self.send(code, in_data)
        _, data = self._recv_chunk()
        if out_size is not None and len(data) != out_size:
            raise errors.Everything3Error(
                errors.ERROR_BAD_RESPONSE,
                f"expected {out_size} bytes, got {len(data)}",
            )
        return data

    def ioctrl_dword(self, code, in_data=b"", out_size=4):
        return struct.unpack("<I", self.ioctrl(code, in_data, out_size))[0]

    def ioctrl_string(self, code, in_data=b""):
        return self.ioctrl(code, in_data).decode("utf-8", "replace")

    def ioctrl_stream(self, code, in_data=b"", threaded=False):
        """Send a request and return a ResponseStream for a chunked reply.

        With ``threaded=True`` the reply is read by a background thread so the
        pipe transfer overlaps parsing. Callers must not issue another request
        on the same client until the stream is closed.
        """
        self.send(code, in_data)
        return ResponseStream(self, threaded=threaded)

    @staticmethod
    def _raise_for_response_code(code):
        mapping = {
            constants.RESPONSE_ERROR_BAD_REQUEST: errors.ERROR_BAD_REQUEST,
            constants.RESPONSE_ERROR_CANCELLED: errors.ERROR_CANCELLED,
            constants.RESPONSE_ERROR_NOT_FOUND: errors.ERROR_PROPERTY_NOT_FOUND,
            constants.RESPONSE_ERROR_OUT_OF_MEMORY: errors.ERROR_SERVER,
            constants.RESPONSE_ERROR_INVALID_COMMAND: errors.ERROR_INVALID_COMMAND,
        }
        err = mapping.get(code, errors.ERROR_BAD_RESPONSE)
        raise errors.Everything3Error(err, f"server response code {code}")

    # -- low level read/write --------------------------------------------------

    def _write_all(self, data):
        buf = ctypes.create_string_buffer(data)
        total = 0
        while total < len(data):
            written = wt.DWORD(0)
            ok = _WriteFile(
                self._handle,
                ctypes.byref(buf, total),
                len(data) - total,
                ctypes.byref(written),
                None,
            )
            if not ok:
                raise errors.Everything3Error(errors.ERROR_DISCONNECTED, "write failed")
            total += written.value

    def _read_all(self, size):
        buf = ctypes.create_string_buffer(size)
        total = 0
        while total < size:
            numread = wt.DWORD(0)
            ok = _ReadFile(
                self._handle,
                ctypes.byref(buf, total),
                size - total,
                ctypes.byref(numread),
                None,
            )
            if not ok or numread.value == 0:
                raise errors.Everything3Error(errors.ERROR_DISCONNECTED, "read failed")
            total += numread.value
        return buf.raw
