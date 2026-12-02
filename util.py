"""Low-level wire format helpers for the Everything3 IPC protocol.

Implements the variable-length quantity encoding, UTF-8 pstring helpers, and
the chunked response stream reader used by search/find/journal responses.
"""

import struct

from . import constants, errors


# ---------------------------------------------------------------------------
# Variable length quantity (VLQ) encoding. Used for lengths and counts.
# Encoding scheme (from Everything3.c _everything3_copy_len_vlq):
#   value < 0xff                      -> 1 byte
#   value - 0xff < 0xffff             -> 0xff + WORD
#   value - 0xffffffff < 0xffffffff   -> 0xff,0xffff + DWORD
#   otherwise                         -> 0xff,0xffff,0xffffffff + QWORD
# ---------------------------------------------------------------------------
def encode_len_vlq(value):
    buf = bytearray()
    if value < 0xFF:
        buf.append(value)
        return bytes(buf)
    buf.append(0xFF)
    value -= 0xFF
    if value < 0xFFFF:
        buf.extend(struct.pack("<H", value))
        return bytes(buf)
    buf.extend(struct.pack("<H", 0xFFFF))
    value -= 0xFFFF
    if value < 0xFFFFFFFF:
        buf.extend(struct.pack("<I", value))
        return bytes(buf)
    buf.extend(struct.pack("<I", 0xFFFFFFFF))
    value -= 0xFFFFFFFF
    buf.extend(struct.pack("<Q", value))
    return bytes(buf)


def decode_len_vlq(reader):
    """Read a VLQ length/count from *reader* (an object with read(n)).

    Mirrors _everything3_stream_read_len_vlq. Returns the decoded value or
    raises Everything3Error(ERROR_BAD_RESPONSE) if the stream ends early.
    """
    first = reader.read(1)
    if len(first) != 1:
        raise errors.Everything3Error(errors.ERROR_BAD_RESPONSE, "truncated VLQ length")
    b = first[0]
    if b < 0xFF:
        return b
    start = 0xFF
    w = struct.unpack("<H", reader.read(2))[0]
    if w < 0xFFFF:
        return start + w
    start += 0xFFFF
    dw = struct.unpack("<I", reader.read(4))[0]
    if dw < 0xFFFFFFFF:
        return start + dw
    start += 0xFFFFFFFF
    q = struct.unpack("<Q", reader.read(8))[0]
    if q < 0xFFFFFFFFFFFFFFFF:
        return start + q
    raise errors.Everything3Error(errors.ERROR_BAD_RESPONSE, "invalid VLQ length")


# ---------------------------------------------------------------------------
# UTF-8 pstring helpers.
# Wire layout (64-bit client): 1 byte len; if len == 255, a SIZE_T (8 bytes)
# real length follows, then the UTF-8 text. Len 0 means an empty string.
# ---------------------------------------------------------------------------
class PString:
    """A length-prefixed UTF-8 string. ``data`` is the raw text bytes."""

    __slots__ = ("data",)

    def __init__(self, data=b""):
        self.data = data

    @property
    def length(self):
        return len(self.data)

    def text(self, errors_mode="replace"):
        return self.data.decode("utf-8", errors_mode)

    def __repr__(self):
        return f"PString({self.data!r})"

    def __bytes__(self):
        return self.data

    def __eq__(self, other):
        if isinstance(other, PString):
            return self.data == other.data
        return self.data == other

    def __hash__(self):
        return hash(self.data)


def pstring_from_bytes(buf):
    """Decode a wire-format pstring (VLQ length + UTF-8 text) from bytes."""
    reader = _BytesReader(buf)
    length = decode_len_vlq(reader)
    return PString(reader.read(length))


class _BytesReader:
    __slots__ = ("buf", "off")

    def __init__(self, buf):
        self.buf = buf
        self.off = 0

    def read(self, n):
        end = self.off + n
        if end > len(self.buf):
            raise errors.Everything3Error(
                errors.ERROR_BAD_RESPONSE, "truncated pstring"
            )
        data = self.buf[self.off : end]
        self.off = end
        return data


# ---------------------------------------------------------------------------
# Chunked response stream reader.
#
# The server replies to search / find-first / read-journal with one or more
# response messages. Each message has a header {code, size}; code 100
# (RESPONSE_OK_MORE_DATA) means another response follows, code 200
# (RESPONSE_OK) is the last chunk. This reader transparently pulls chunks so
# callers can read a logically continuous byte stream.
# ---------------------------------------------------------------------------
class ResponseStream:
    """A chunked response stream, optionally fed by a background reader thread.

    With ``threaded=True`` a daemon thread pulls response messages from the pipe
    into a bounded queue while the consumer parses earlier chunks, so the pipe
    transfer overlaps the parse. Only the reader thread touches the client's
    pipe handle while a stream is active.
    """

    _DONE = object()

    def __init__(self, client, threaded=False, max_prefetch=8):
        self._client = client
        self.threaded = threaded
        self._buf = None
        self._p = 0
        self._avail = 0
        self._got_last = False
        self.error_code = 0
        self._queue = None
        self._thread = None
        if threaded:
            import queue
            import threading

            self._queue = queue.Queue(maxsize=max_prefetch)
            self._thread = threading.Thread(
                target=self._reader_loop, name="everything3-reader", daemon=True
            )
            self._thread.start()

    def _reader_loop(self):
        """Background thread: pull response messages into the queue so parsing
        can overlap with the next ReadFile. Always drains the full response so
        the pipe is left clean for the next request."""
        try:
            while True:
                code, data = self._client._recv_chunk()
                self._queue.put((code, data))
                if code == constants.RESPONSE_OK:
                    return
        except errors.Everything3Error as e:
            self._queue.put(("error", e.code))
        except Exception:
            self._queue.put(("error", errors.ERROR_BAD_RESPONSE))
        finally:
            self._queue.put(self._DONE)

    def close(self):
        """Wait for the reader thread to finish draining the response.

        Safe to call even when the stream was already fully consumed. Needed
        before issuing another request on the same client.
        """
        if self._thread is None:
            return
        if not self._thread.is_alive():
            return
        while True:
            item = self._queue.get()
            if item is self._DONE:
                return

    def _refill(self):
        if self._avail:
            return
        if self._got_last:
            self.error_code = errors.ERROR_BAD_RESPONSE
            return
        if self._queue is not None:
            item = self._queue.get()
            if item is self._DONE:
                self.error_code = errors.ERROR_BAD_RESPONSE
                return
            if item[0] == "error":
                self._got_last = True
                self.error_code = item[1]
                return
            code, data = item
        else:
            try:
                code, data = self._client._recv_chunk()
            except errors.Everything3Error as e:
                # Server error mid-stream: stop reading, report the error code.
                self._got_last = True
                self.error_code = e.code
                return
        if code == constants.RESPONSE_OK:
            self._got_last = True
        self._buf = data
        self._p = 0
        self._avail = len(data)

    def read_chunk(self):
        """Return the next raw chunk as bytes (b'' when the stream is done)."""
        if self._avail:
            data = self._buf[self._p : self._p + self._avail]
            self._p += self._avail
            self._avail = 0
            return data
        if self._got_last:
            return b""
        self._refill()
        if self.error_code or not self._avail:
            return b""
        data = self._buf[self._p : self._p + self._avail]
        self._p += self._avail
        self._avail = 0
        return data

    def read(self, size):
        """Mirrors _everything3_stream_read_data: returns exactly *size* bytes.

        If the stream runs out early (EOF on a mid-stream read, server error),
        remaining bytes are zero-filled and error_code is set, like the C code.
        """
        if self._avail >= size:
            # Fast path: the request is fully covered by the current chunk.
            data = self._buf[self._p : self._p + size]
            self._p += size
            self._avail -= size
            return data
        out = bytearray()
        run = size
        while run:
            self._refill()
            if self.error_code:
                out.extend(b"\x00" * run)
                return bytes(out)
            chunk = min(run, self._avail)
            out.extend(self._buf[self._p : self._p + chunk])
            self._p += chunk
            self._avail -= chunk
            run -= chunk
        return bytes(out)

    def skip(self, size):
        run = size
        while run:
            self._refill()
            if self.error_code:
                self._avail = 0
                return
            chunk = min(run, self._avail)
            self._p += chunk
            self._avail -= chunk
            run -= chunk

    def read_rest(self):
        """Read all remaining bytes of the stream into a single bytes object.

        On a mid-stream server error the bytes read so far are returned and
        ``error_code`` stays set.
        """
        parts = []
        while True:
            if self._avail:
                parts.append(self._buf[self._p : self._p + self._avail])
                self._p += self._avail
                self._avail = 0
            if self._got_last:
                return b"".join(parts)
            self._refill()
            if self.error_code:
                return b"".join(parts)

    def read_byte(self):
        return self.read(1)[0]

    def read_word(self):
        return struct.unpack("<H", self.read(2))[0]

    def read_dword(self):
        return struct.unpack("<I", self.read(4))[0]

    def read_int8(self):
        return struct.unpack("<b", self.read(1))[0]

    def read_int16(self):
        return struct.unpack("<h", self.read(2))[0]

    def read_int32(self):
        return struct.unpack("<i", self.read(4))[0]

    def read_int64(self):
        return struct.unpack("<q", self.read(8))[0]

    def read_uint64(self):
        return struct.unpack("<Q", self.read(8))[0]

    def read_float(self):
        return struct.unpack("<f", self.read(4))[0]

    def read_double(self):
        return struct.unpack("<d", self.read(8))[0]

    def read_size_t(self):
        # The 64-bit client always tells the server SIZE_T is 64-bit.
        return self.read_uint64()

    def read_len_vlq(self):
        return decode_len_vlq(self)

    def read_utf8_string(self):
        """Read a VLQ-length-prefixed UTF-8 string as a PString."""
        length = self.read_len_vlq()
        return PString(self.read(length))
