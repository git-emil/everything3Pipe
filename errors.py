"""Error codes and exceptions for the Everything3 IPC protocol port.

The numeric codes mirror EVERYTHING3_ERROR_* from the C SDK (Everything3.h).
"""

# Everything3_GetLastError() values.
OK = 0
ERROR_OUT_OF_MEMORY = 0xE0000001
ERROR_IPC_PIPE_NOT_FOUND = 0xE0000002
ERROR_DISCONNECTED = 0xE0000003
ERROR_INVALID_PARAMETER = 0xE0000004
ERROR_BAD_REQUEST = 0xE0000005
ERROR_CANCELLED = 0xE0000006
ERROR_PROPERTY_NOT_FOUND = 0xE0000007
ERROR_SERVER = 0xE0000008
ERROR_INVALID_COMMAND = 0xE0000009
ERROR_BAD_RESPONSE = 0xE000000A
ERROR_INSUFFICIENT_BUFFER = 0xE000000B
ERROR_SHUTDOWN = 0xE000000C
ERROR_INVALID_PROPERTY_VALUE_TYPE = 0xE000000D

# Windows error codes referenced by the C SDK.
ERROR_OUTOFMEMORY = 14
ERROR_CANCELLED_WIN32 = 1223  # ERROR_CANCELLED


class Everything3Error(Exception):
    """Raised when an Everything3 IPC request fails.

    The ``code`` attribute holds one of the ERROR_* constants above.
    """

    def __init__(self, code, message=None):
        self.code = code
        if message is None:
            message = _ERROR_NAMES.get(code, "unknown Everything3 error")
        super().__init__(f"Everything3 error 0x{code & 0xFFFFFFFF:08X} ({message})")


_ERROR_NAMES = {
    OK: "no error detected",
    ERROR_OUT_OF_MEMORY: "out of memory",
    ERROR_IPC_PIPE_NOT_FOUND: "IPC pipe server not found (Everything search client is not running)",
    ERROR_DISCONNECTED: "disconnected from pipe server",
    ERROR_INVALID_PARAMETER: "invalid parameter",
    ERROR_BAD_REQUEST: "bad request",
    ERROR_CANCELLED: "user cancelled",
    ERROR_PROPERTY_NOT_FOUND: "property not found",
    ERROR_SERVER: "server error (server out of memory)",
    ERROR_INVALID_COMMAND: "invalid command",
    ERROR_BAD_RESPONSE: "bad server response",
    ERROR_INSUFFICIENT_BUFFER: "not enough room to store response data",
    ERROR_SHUTDOWN: "shutdown initiated by user",
    ERROR_INVALID_PROPERTY_VALUE_TYPE: "property value type is incorrect",
}


def error_name(code):
    """Return a short human readable name for an error code."""
    return _ERROR_NAMES.get(code, f"0x{code & 0xFFFFFFFF:08X}")
