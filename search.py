"""Search state, request encoding, and result list parsing.

The wire format mirrors Everything3.c:

* Search requests (SEARCH / GET_RESULTS / SORT) are one packet built from the
  search state: search flags, VLQ text length + UTF-8 text, two SIZE_T
  viewport fields, a VLQ sort list, and a VLQ property request list.
* Responses are chunked streams (see util.ResponseStream). The first DWORD is
  the valid flags (which echo SEARCH_FLAG_64BIT / SEARCH_FLAG_TOTAL_SIZE),
  followed by counts, viewport, sort/property-request descriptors, then one
  record per viewport item. Each record starts with a flags byte and then one
  value per property request.
"""

import struct

from . import constants, errors
from .util import PString, decode_len_vlq, encode_len_vlq

_SIZE_MAX = 0xFFFFFFFFFFFFFFFF

_PSTRING_TYPES = frozenset(
    [
        constants.PROPERTY_VALUE_TYPE_PSTRING,
        constants.PROPERTY_VALUE_TYPE_PSTRING_MULTISTRING,
        constants.PROPERTY_VALUE_TYPE_PSTRING_STRING_REFERENCE,
        constants.PROPERTY_VALUE_TYPE_PSTRING_FOLDER_REFERENCE,
        constants.PROPERTY_VALUE_TYPE_PSTRING_FILE_OR_FOLDER_REFERENCE,
    ]
)

_PROPERTY_VARIANT_STRING_TYPES = frozenset(
    [
        constants.PROPERTY_VARIANT_TYPE_STRING_BSTR,
        constants.PROPERTY_VARIANT_TYPE_STRING_LPWSTR,
        constants.PROPERTY_VARIANT_TYPE_STRING_LPSTR,
        constants.PROPERTY_VARIANT_TYPE_BLOB,
    ]
)

# propvariant array element formats: (struct format, element size).
_PROPERTY_VARIANT_ARRAY_ITEM = {
    constants.PROPERTY_VARIANT_TYPE_ARRAY_BYTE_UI1: ("B", 1),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_WORD_UI2: ("H", 2),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_DWORD_UI4: ("I", 4),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_UINT64_UI8: ("Q", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_UINT64_FILETIME: ("Q", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_CHAR_I1: ("b", 1),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT16_I2: ("h", 2),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT16_BOOL: ("h", 2),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT32_I4: ("i", 4),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT32_ERROR: ("i", 4),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT64_I8: ("q", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_INT64_CY: ("q", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_FLOAT_R4: ("f", 4),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_DOUBLE_R8: ("d", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_DOUBLE_DATE: ("d", 8),
    constants.PROPERTY_VARIANT_TYPE_ARRAY_CLSID: (None, 16),
}

_PROPERTY_VARIANT_ARRAY_STRING_TYPES = frozenset(
    [
        constants.PROPERTY_VARIANT_TYPE_ARRAY_STRING_BSTR,
        constants.PROPERTY_VARIANT_TYPE_ARRAY_STRING_LPWSTR,
        constants.PROPERTY_VARIANT_TYPE_ARRAY_STRING_LPSTR,
    ]
)


class SearchSort:
    """One search sort column (Everything3_AddSort)."""

    __slots__ = ("ascending", "property_id")

    def __init__(self, property_id, ascending=True):
        self.property_id = property_id
        self.ascending = ascending


class SearchPropertyRequest:
    """One requested result property (Everything3_AddRequestProperty)."""

    __slots__ = ("format", "highlight", "property_id")

    def __init__(self, property_id, highlight=False, format=False):
        self.property_id = property_id
        self.highlight = highlight
        self.format = format


class SearchState:
    """Mutable search settings. The same state can be queried repeatedly.

    Defaults match the C SDK: 64-bit SIZE_T, viewport of all results, no
    sorts and no property requests (so only names are returned).
    """

    def __init__(self):
        self.search_text = ""
        self.search_flags = constants.SEARCH_FLAG_64BIT
        self.viewport_offset = 0
        self.viewport_count = None  # None means all results (SIZE_MAX).
        self.sort_list = []
        self.property_requests = []

    # -- setters -----------------------------------------------------------

    def set_search_text(self, text):
        self.search_text = text

    def set_search_flags(self, flags):
        self.search_flags = constants.SEARCH_FLAG_64BIT | flags

    def set_viewport(self, offset, count):
        self.viewport_offset = offset
        self.viewport_count = count

    def set_folders_first(self, mode):
        """mode: SEARCH_FOLDERS_FIRST_ASCENDING / _ALWAYS / _NEVER / _DESCENDING."""
        self.search_flags &= ~0x600
        self.search_flags |= {
            constants.SEARCH_FOLDERS_FIRST_ASCENDING: constants.SEARCH_FLAG_FOLDERS_FIRST_ASCENDING,
            constants.SEARCH_FOLDERS_FIRST_ALWAYS: constants.SEARCH_FLAG_FOLDERS_FIRST_ALWAYS,
            constants.SEARCH_FOLDERS_FIRST_NEVER: constants.SEARCH_FLAG_FOLDERS_FIRST_NEVER,
            constants.SEARCH_FOLDERS_FIRST_DESCENDING: constants.SEARCH_FLAG_FOLDERS_FIRST_DESCENDING,
        }[mode]

    def add_sort(self, property_id, ascending=True):
        self.sort_list.append(SearchSort(property_id, ascending))

    def clear_sorts(self):
        self.sort_list.clear()

    def add_property_request(self, property_id, highlight=False, format=False):
        self.property_requests.append(
            SearchPropertyRequest(property_id, highlight, format)
        )

    def clear_property_requests(self):
        self.property_requests.clear()

    # -- encoding ----------------------------------------------------------

    def encode(self, extra_flags=0):
        """Build the search request packet as bytes."""
        text = self.search_text.encode("utf-8")
        out = bytearray()
        out.extend(struct.pack("<I", self.search_flags | extra_flags))
        out.extend(encode_len_vlq(len(text)))
        out.extend(text)
        out.extend(struct.pack("<Q", self.viewport_offset))
        out.extend(
            struct.pack(
                "<Q", _SIZE_MAX if self.viewport_count is None else self.viewport_count
            )
        )
        out.extend(encode_len_vlq(len(self.sort_list)))
        for sort in self.sort_list:
            flags = 0 if sort.ascending else constants.SEARCH_SORT_FLAG_DESCENDING
            out.extend(struct.pack("<II", sort.property_id, flags))
        out.extend(encode_len_vlq(len(self.property_requests)))
        for request in self.property_requests:
            flags = 0
            if request.format:
                flags |= constants.SEARCH_PROPERTY_REQUEST_FLAG_FORMAT
            if request.highlight:
                flags |= constants.SEARCH_PROPERTY_REQUEST_FLAG_HIGHLIGHT
            out.extend(struct.pack("<II", request.property_id, flags))
        return bytes(out)


class PropertyRequestInfo:
    """A property request as echoed back in the result list header."""

    __slots__ = ("flags", "property_id", "value_type")

    def __init__(self, property_id, flags, value_type):
        self.property_id = property_id
        self.flags = flags
        self.value_type = value_type


class ResultItem:
    """A single search result row. ``properties`` maps property id to value."""

    __slots__ = ("flags", "properties")

    def __init__(self):
        self.flags = 0
        self.properties = {}

    @property
    def is_folder(self):
        return bool(self.flags & constants.RESULT_LIST_ITEM_FLAG_FOLDER)

    @property
    def is_root(self):
        return bool(self.flags & constants.RESULT_LIST_ITEM_FLAG_ROOT)

    def get(self, property_id, default=None):
        """Return the value for *property_id* if it was requested, else default."""
        return self.properties.get(property_id, default)


class ResultList:
    """Parsed search results.

    ``items`` holds one ResultItem per viewport row. Property values are
    Python objects:

    * PSTRING / PROPVARIANT strings      -> PString (or None when empty)
    * BYTE/WORD/DWORD/SIZE_T/UINT64/INT32 -> int
    * UINT128                            -> (lo, hi) tuple of ints
    * DIMENSIONS                         -> (width, height) tuple
    * BLOB8 / BLOB16                     -> bytes (or None when empty)
    * PROPVARIANT                        -> PropVariant
    """

    def __init__(self):
        self.valid_flags = 0
        self.folder_result_count = 0
        self.file_result_count = 0
        self.total_result_size = None
        self.viewport_offset = 0
        self.viewport_count = 0
        self.sorts = []
        self.property_requests = []
        self.items = []

    @property
    def count(self):
        return len(self.items)

    def to_dicts(self):
        """Return the results as a list of plain dicts.

        Each dict maps a requested property id to its value. String values are
        returned as ``str``, everything else as its native Python type (int,
        bytes, tuple, or the inner value of a PropVariant).
        """
        return [
            {pid: _plain_value(value) for pid, value in item.properties.items()}
            for item in self.items
        ]

    def is_folder(self, index):
        return self.items[index].is_folder

    def get(self, index, property_id, default=None):
        return self.items[index].get(property_id, default)


class PropVariant:
    """A PROPVARIANT-like value. ``type`` is a PROPERTY_VARIANT_TYPE_* code."""

    __slots__ = ("type", "value")

    def __init__(self, type, value):
        self.type = type
        self.value = value

    def __repr__(self):
        return f"PropVariant({self.type}, {self.value!r})"


def search(client, search_state, command=constants.COMMAND_SEARCH, extra_flags=0):
    """Run a search and parse the result list.

    *command* can be COMMAND_SEARCH, COMMAND_GET_RESULTS or COMMAND_SORT.
    """
    stream = client.ioctrl_stream(command, search_state.encode(extra_flags))
    return parse_result_list(stream)


def parse_result_list(stream):
    """Parse a ResultList from a ResponseStream (mirrors Everything3.c)."""
    result_list = ResultList()
    _read_result_header(stream, result_list)

    try:
        readers = _build_fast_readers(result_list.property_requests)
        if readers is not None:
            if stream.threaded:
                result_list.items = _parse_items_streaming(
                    stream, readers, result_list.viewport_count
                )
            else:
                rest = stream.read_rest()
                result_list.items, _ = _parse_items_fast(
                    rest, 0, readers, result_list.viewport_count
                )
        else:
            _parse_items_slow(stream, result_list)

        if stream.error_code:
            raise errors.Everything3Error(stream.error_code)
        return result_list
    finally:
        stream.close()


def parse_result_dicts(stream):
    """Parse a search response directly into ``[{property_id: value}, ...]``.

    Strings are decoded to ``str`` immediately; no ResultItem/PString objects
    are built. Falls back to the general path when a property value type is
    not supported by the fast readers.
    """
    return parse_result_dicts_with_count(stream)[1]


def parse_result_dicts_with_count(stream):
    """Like parse_result_dicts but also returns the total result count.

    Returns ``(folder_count + file_count, rows)``.
    """
    result_list = ResultList()
    _read_result_header(stream, result_list)

    try:
        readers = _build_dict_readers(result_list.property_requests)
        if readers is not None:
            if stream.threaded:
                rows = _parse_dicts_streaming(
                    stream, readers, result_list.viewport_count
                )
            else:
                rest = stream.read_rest()
                rows, _ = _parse_dicts_fast(
                    rest, 0, readers, result_list.viewport_count
                )
        else:
            _parse_items_slow(stream, result_list)
            rows = result_list.to_dicts()

        if stream.error_code:
            raise errors.Everything3Error(stream.error_code)
        return result_list.folder_result_count + result_list.file_result_count, rows
    finally:
        stream.close()


def _read_result_header(stream, result_list):
    """Read the shared result list header into *result_list*."""
    result_list.valid_flags = stream.read_dword()
    result_list.folder_result_count = stream.read_size_t()
    result_list.file_result_count = stream.read_size_t()
    if result_list.valid_flags & constants.SEARCH_FLAG_TOTAL_SIZE:
        result_list.total_result_size = stream.read_uint64()
    result_list.viewport_offset = stream.read_size_t()
    result_list.viewport_count = stream.read_size_t()

    sort_count = stream.read_len_vlq()
    result_list.sorts = [
        (stream.read_dword(), stream.read_dword()) for _ in range(sort_count)
    ]

    property_request_count = stream.read_len_vlq()
    for _ in range(property_request_count):
        result_list.property_requests.append(
            PropertyRequestInfo(
                stream.read_dword(), stream.read_dword(), stream.read_byte()
            )
        )


def _parse_items_slow(stream, result_list):
    for _ in range(result_list.viewport_count):
        item = ResultItem()
        item.flags = stream.read_byte()
        for info in result_list.property_requests:
            item.properties[info.property_id] = _read_property_value(stream, info)
        result_list.items.append(item)


# ---------------------------------------------------------------------------
# Fast bulk item parser.
#
# When every property request has a fixed-size or VLQ-prefixed value type the
# result rows can be parsed straight from the buffered response bytes, avoiding
# the per-field method calls and bytearray allocations of the general reader.
# ---------------------------------------------------------------------------


def _build_fast_readers(property_requests):
    """Return (property_id, reader) pairs or None if not all are supported."""
    readers = []
    for info in property_requests:
        reader = _fast_value_reader(info)
        if reader is None:
            return None
        readers.append((info.property_id, reader))
    return readers


def _build_dict_readers(property_requests):
    """Like _build_fast_readers but decodes strings to str immediately."""
    readers = []
    for info in property_requests:
        reader = _fast_value_reader(info)
        if reader is None:
            return None
        if reader is _fast_pstring:
            reader = _fast_pstring_str
        readers.append((info.property_id, reader))
    return readers


def _fast_value_reader(info):
    if info.flags & (
        constants.SEARCH_PROPERTY_REQUEST_FLAG_FORMAT
        | constants.SEARCH_PROPERTY_REQUEST_FLAG_HIGHLIGHT
    ):
        return _fast_pstring
    value_type = info.value_type
    if value_type in _PSTRING_TYPES:
        return _fast_pstring
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_BYTE,
        constants.PROPERTY_VALUE_TYPE_BYTE_GET_TEXT,
    ):
        return _fast_byte
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_WORD,
        constants.PROPERTY_VALUE_TYPE_WORD_GET_TEXT,
    ):
        return _fast_word
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_DWORD,
        constants.PROPERTY_VALUE_TYPE_DWORD_FIXED_Q1K,
        constants.PROPERTY_VALUE_TYPE_DWORD_GET_TEXT,
    ):
        return _fast_dword
    if value_type == constants.PROPERTY_VALUE_TYPE_UINT64:
        return _fast_uint64
    if value_type == constants.PROPERTY_VALUE_TYPE_UINT128:
        return _fast_uint128
    if value_type == constants.PROPERTY_VALUE_TYPE_DIMENSIONS:
        return _fast_dimensions
    if value_type == constants.PROPERTY_VALUE_TYPE_SIZE_T:
        return _fast_uint64
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_INT32_FIXED_Q1K,
        constants.PROPERTY_VALUE_TYPE_INT32_FIXED_Q1M,
    ):
        return _fast_int32
    if value_type == constants.PROPERTY_VALUE_TYPE_BLOB8:
        return _fast_blob8
    if value_type == constants.PROPERTY_VALUE_TYPE_BLOB16:
        return _fast_blob16
    return None


def _fast_len_vlq(buf, pos):
    """Decode the ladder VLQ from a flat buffer; returns (length, new_pos)."""
    b = buf[pos]
    pos += 1
    if b < 0xFF:
        return b, pos
    length = 0xFF
    w = struct.unpack_from("<H", buf, pos)[0]
    pos += 2
    if w < 0xFFFF:
        return length + w, pos
    length += 0xFFFF
    dw = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    if dw < 0xFFFFFFFF:
        return length + dw, pos
    length += 0xFFFFFFFF
    q = struct.unpack_from("<Q", buf, pos)[0]
    pos += 8
    return length + q, pos


def _fast_pstring(buf, pos):
    length, pos = _fast_len_vlq(buf, pos)
    if not length:
        return None, pos
    return PString(buf[pos : pos + length]), pos + length


def _fast_pstring_str(buf, pos):
    length, pos = _fast_len_vlq(buf, pos)
    if not length:
        return None, pos
    return buf[pos : pos + length].decode("utf-8", "replace"), pos + length


def _fast_byte(buf, pos):
    return buf[pos], pos + 1


def _fast_word(buf, pos):
    return struct.unpack_from("<H", buf, pos)[0], pos + 2


def _fast_dword(buf, pos):
    return struct.unpack_from("<I", buf, pos)[0], pos + 4


def _fast_uint64(buf, pos):
    return struct.unpack_from("<Q", buf, pos)[0], pos + 8


def _fast_int32(buf, pos):
    return struct.unpack_from("<i", buf, pos)[0], pos + 4


def _fast_uint128(buf, pos):
    lo = struct.unpack_from("<Q", buf, pos)[0]
    hi = struct.unpack_from("<Q", buf, pos + 8)[0]
    return (lo, hi), pos + 16


def _fast_dimensions(buf, pos):
    w = struct.unpack_from("<I", buf, pos)[0]
    h = struct.unpack_from("<I", buf, pos + 4)[0]
    return (w, h), pos + 8


def _fast_blob8(buf, pos):
    length = buf[pos]
    if not length:
        return None, pos + 1
    return buf[pos + 1 : pos + 1 + length], pos + 1 + length


def _fast_blob16(buf, pos):
    length = struct.unpack_from("<H", buf, pos)[0]
    if not length:
        return None, pos + 2
    return buf[pos + 2 : pos + 2 + length], pos + 2 + length


def _parse_items_fast(buf, offset, readers, count):
    """Parse *count* item records from a flat buffer using prepared readers."""
    items = []
    pos = offset
    size = len(buf)
    pids = [pid for pid, _ in readers]
    funcs = [fn for _, fn in readers]
    append = items.append
    if len(funcs) == 1:
        pid = pids[0]
        fn = funcs[0]
        for _ in range(count):
            if pos >= size:
                break
            flags = buf[pos]
            pos += 1
            value, pos = fn(buf, pos)
            item = ResultItem()
            item.flags = flags
            item.properties = {pid: value}
            append(item)
    else:
        n = len(funcs)
        for _ in range(count):
            if pos >= size:
                break
            flags = buf[pos]
            pos += 1
            props = {}
            for i in range(n):
                value, pos = funcs[i](buf, pos)
                props[pids[i]] = value
            item = ResultItem()
            item.flags = flags
            item.properties = props
            append(item)
    return items, pos


def _parse_dicts_fast(buf, offset, readers, count):
    """Parse *count* item records directly into plain dicts."""
    rows = []
    pos = offset
    size = len(buf)
    pids = [pid for pid, _ in readers]
    funcs = [fn for _, fn in readers]
    append = rows.append
    if len(funcs) == 1:
        pid = pids[0]
        fn = funcs[0]
        for _ in range(count):
            if pos >= size:
                break
            pos += 1  # skip the item flags byte
            value, pos = fn(buf, pos)
            append({pid: value})
    else:
        n = len(funcs)
        for _ in range(count):
            if pos >= size:
                break
            pos += 1  # skip the item flags byte
            row = {}
            for i in range(n):
                value, pos = funcs[i](buf, pos)
                row[pids[i]] = value
            append(row)
    return rows, pos


def _iter_rows_streaming(stream, pids, funcs, count):
    """Yield (flags, props) tuples, parsing chunks as they arrive.

    Rows that straddle a chunk boundary are buffered until the rest arrives,
    so the pipe transfer overlaps the parse instead of first joining all
    bytes. Used when the stream is fed by a background reader thread.
    """
    n = len(funcs)
    pending = b""
    parsed = 0
    while parsed < count:
        pos = 0
        size = len(pending)
        while parsed < count and pos < size:
            try:
                flags = pending[pos]
                p = pos + 1
                props = {}
                for i in range(n):
                    value, p = funcs[i](pending, p)
                    props[pids[i]] = value
            except (IndexError, struct.error):
                break
            if p > size:
                break
            yield flags, props
            parsed += 1
            pos = p
        chunk = stream.read_chunk()
        if not chunk:
            return
        tail = pending[pos:]
        pending = tail + chunk if tail else chunk


def _parse_items_streaming(stream, readers, count):
    pids = [pid for pid, _ in readers]
    funcs = [fn for _, fn in readers]
    items = []
    append = items.append
    for flags, props in _iter_rows_streaming(stream, pids, funcs, count):
        item = ResultItem()
        item.flags = flags
        item.properties = props
        append(item)
    return items


def _parse_dicts_streaming(stream, readers, count):
    pids = [pid for pid, _ in readers]
    funcs = [fn for _, fn in readers]
    n = len(funcs)
    rows = []
    append = rows.append
    pending = b""
    while len(rows) < count:
        pos = 0
        size = len(pending)
        while len(rows) < count and pos < size:
            p = pos + 1
            row = {}
            try:
                for i in range(n):
                    value, p = funcs[i](pending, p)
                    row[pids[i]] = value
            except (IndexError, struct.error):
                break
            if p > size:
                break
            append(row)
            pos = p
        chunk = stream.read_chunk()
        if not chunk:
            break
        tail = pending[pos:]
        pending = tail + chunk if tail else chunk
    return rows


def _read_property_value(stream, info):
    if info.flags & (
        constants.SEARCH_PROPERTY_REQUEST_FLAG_FORMAT
        | constants.SEARCH_PROPERTY_REQUEST_FLAG_HIGHLIGHT
    ):
        return _read_pstring(stream)

    value_type = info.value_type
    if value_type in _PSTRING_TYPES:
        return _read_pstring(stream)
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_BYTE,
        constants.PROPERTY_VALUE_TYPE_BYTE_GET_TEXT,
    ):
        return stream.read_byte()
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_WORD,
        constants.PROPERTY_VALUE_TYPE_WORD_GET_TEXT,
    ):
        return stream.read_word()
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_DWORD,
        constants.PROPERTY_VALUE_TYPE_DWORD_FIXED_Q1K,
        constants.PROPERTY_VALUE_TYPE_DWORD_GET_TEXT,
    ):
        return stream.read_dword()
    if value_type == constants.PROPERTY_VALUE_TYPE_UINT64:
        return stream.read_uint64()
    if value_type == constants.PROPERTY_VALUE_TYPE_UINT128:
        return (stream.read_uint64(), stream.read_uint64())
    if value_type == constants.PROPERTY_VALUE_TYPE_DIMENSIONS:
        return (stream.read_dword(), stream.read_dword())
    if value_type == constants.PROPERTY_VALUE_TYPE_SIZE_T:
        return stream.read_size_t()
    if value_type in (
        constants.PROPERTY_VALUE_TYPE_INT32_FIXED_Q1K,
        constants.PROPERTY_VALUE_TYPE_INT32_FIXED_Q1M,
    ):
        return stream.read_int32()
    if value_type == constants.PROPERTY_VALUE_TYPE_BLOB8:
        length = stream.read_byte()
        return stream.read(length) if length else None
    if value_type == constants.PROPERTY_VALUE_TYPE_BLOB16:
        length = stream.read_word()
        return stream.read(length) if length else None
    if value_type == constants.PROPERTY_VALUE_TYPE_PROPVARIANT:
        return _read_propvariant(stream)
    # Unknown value type: the wire format cannot be known, skip nothing.
    return None


def _read_pstring(stream):
    length = stream.read_len_vlq()
    if not length:
        return None
    return PString(stream.read(length))


def _plain_value(value):
    """Convert a parsed property value into a plain Python object."""
    if isinstance(value, PString):
        return value.text()
    if isinstance(value, PropVariant):
        if isinstance(value.value, list):
            return [_plain_value(item) for item in value.value]
        return value.value
    return value


def _read_propvariant(stream):
    variant_type = stream.read_byte()
    value = None

    if variant_type in (
        constants.PROPERTY_VARIANT_TYPE_EMPTY,
        constants.PROPERTY_VARIANT_TYPE_NULL,
    ):
        pass
    elif variant_type == constants.PROPERTY_VARIANT_TYPE_BYTE_UI1:
        value = stream.read_byte()
    elif variant_type == constants.PROPERTY_VARIANT_TYPE_WORD_UI2:
        value = stream.read_word()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_DWORD_UI4,
        constants.PROPERTY_VARIANT_TYPE_DWORD_UINT,
    ):
        value = stream.read_dword()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_UINT64_UI8,
        constants.PROPERTY_VARIANT_TYPE_UINT64_FILETIME,
    ):
        value = stream.read_uint64()
    elif variant_type == constants.PROPERTY_VARIANT_TYPE_CHAR_I1:
        value = stream.read_int8()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_INT16_I2,
        constants.PROPERTY_VARIANT_TYPE_INT16_BOOL,
    ):
        value = stream.read_int16()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_INT32_I4,
        constants.PROPERTY_VARIANT_TYPE_INT32_INT,
        constants.PROPERTY_VARIANT_TYPE_INT32_ERROR,
    ):
        value = stream.read_int32()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_INT64_I8,
        constants.PROPERTY_VARIANT_TYPE_INT64_CY,
    ):
        value = stream.read_int64()
    elif variant_type == constants.PROPERTY_VARIANT_TYPE_FLOAT_R4:
        value = stream.read_float()
    elif variant_type in (
        constants.PROPERTY_VARIANT_TYPE_DOUBLE_R8,
        constants.PROPERTY_VARIANT_TYPE_DOUBLE_DATE,
    ):
        value = stream.read_double()
    elif variant_type == constants.PROPERTY_VARIANT_TYPE_POINTER_CLSID:
        value = stream.read(16)
    elif variant_type in _PROPERTY_VARIANT_STRING_TYPES:
        value = _read_pstring(stream)
    elif variant_type in _PROPERTY_VARIANT_ARRAY_STRING_TYPES:
        count = stream.read_len_vlq()
        if count:
            value = [_read_pstring(stream) for _ in range(count)]
    elif variant_type in _PROPERTY_VARIANT_ARRAY_ITEM:
        item_format, item_size = _PROPERTY_VARIANT_ARRAY_ITEM[variant_type]
        count = stream.read_len_vlq()
        if count:
            raw = stream.read(item_size * count)
            if item_format is None:
                value = [raw[i : i + item_size] for i in range(0, len(raw), item_size)]
            else:
                value = list(struct.unpack("<" + item_format * count, raw))

    return PropVariant(variant_type, value)


def read_vlq(reader):
    """Compatibility helper: read a VLQ value from any byte stream reader."""
    return decode_len_vlq(reader)
