# 2026-12-02 — is_indexing() Methode hinzugefügt (nutzt COMMAND_IS_DB_LOADED als Indikator)

"""High-level Everything3 client.

Wraps the ctypes pipe transport (client.Client) and provides Pythonic methods
mirroring the Everything3 SDK C API. All filename/path inputs are accepted as
Python str (encoded to UTF-8 for the wire). Search results come back as
search.ResultList objects.

Example:

    with Everything3("1.5a") as everything:
        state = SearchState()
        state.set_search_text("python")
        state.add_property_request(constants.PROPERTY_ID_PATH)
        results = everything.search(state)
        for item in results.items:
            print(item.properties.get(constants.PROPERTY_ID_PATH).text())
"""

import struct

from . import constants, errors
from .client import Client
from .search import (
    SearchState,
    parse_result_dicts,
    parse_result_dicts_with_count,
    search,
)

_READ_JOURNAL_REQUEST = struct.Struct("<QQI")


class JournalInfo:
    """EVERYTHING3_JOURNAL_INFO equivalent (all values are UINT64)."""

    __slots__ = (
        "first_item_index",
        "journal_id",
        "max_size",
        "next_item_index",
        "size",
    )

    def __init__(self, journal_id, first_item_index, next_item_index, size, max_size):
        self.journal_id = journal_id
        self.first_item_index = first_item_index
        self.next_item_index = next_item_index
        self.size = size
        self.max_size = max_size

    def __repr__(self):
        return (
            f"JournalInfo(journal_id={self.journal_id}, "
            f"first_item_index={self.first_item_index}, "
            f"next_item_index={self.next_item_index}, "
            f"size={self.size}, max_size={self.max_size})"
        )


class JournalChange:
    """EVERYTHING3_JOURNAL_CHANGEUTF8 equivalent.

    Field values are ints (or 0xFFFFFFFFFFFFFFFF when a flag was not
    requested) and strings are str (or None when a path/name flag was not
    requested). ``type`` is a JOURNAL_CHANGE_TYPE_* code.
    """

    __slots__ = (
        "attributes",
        "change_id",
        "date_accessed",
        "date_created",
        "date_modified",
        "journal_id",
        "new_name",
        "new_parent_date_modified",
        "new_path",
        "old_name",
        "old_parent_date_modified",
        "old_path",
        "size",
        "source_timestamp",
        "timestamp",
        "type",
    )

    UINT64_MAX = 0xFFFFFFFFFFFFFFFF

    def __init__(self, journal_id, type):
        self.journal_id = journal_id
        self.type = type
        self.change_id = self.UINT64_MAX
        self.timestamp = self.UINT64_MAX
        self.source_timestamp = self.UINT64_MAX
        self.old_parent_date_modified = self.UINT64_MAX
        self.old_path = None
        self.old_name = None
        self.size = self.UINT64_MAX
        self.date_created = self.UINT64_MAX
        self.date_modified = self.UINT64_MAX
        self.date_accessed = self.UINT64_MAX
        self.attributes = 0
        self.new_parent_date_modified = self.UINT64_MAX
        self.new_path = None
        self.new_name = None

    @property
    def type_name(self):
        return constants.JOURNAL_CHANGE_TYPE_NAMES.get(self.type, str(self.type))

    @property
    def is_folder_change(self):
        return self.type in (
            constants.JOURNAL_CHANGE_TYPE_FOLDER_CREATE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_DELETE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_RENAME,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_MOVE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_MODIFY,
        )

    def __repr__(self):
        return f"JournalChange({self.type_name}, change_id={self.change_id})"


class FindData:
    """A single find-first-file result (WIN32_FIND_DATA equivalent).

    The date/size fields are ints; use *K or 0xFFFFFFFFFFFFFFFF for
    'not indexed' sentinel values like the C SDK.
    """

    __slots__ = (
        "attributes",
        "date_accessed",
        "date_created",
        "date_modified",
        "filename",
        "size",
    )

    def __init__(
        self, date_created, date_accessed, date_modified, size, attributes, filename
    ):
        self.date_created = date_created
        self.date_accessed = date_accessed
        self.date_modified = date_modified
        self.size = size
        self.attributes = attributes
        self.filename = filename

    @property
    def is_directory(self):
        return bool(self.attributes & constants.FILE_ATTRIBUTE_DIRECTORY)

    def __repr__(self):
        return (
            f"FindData(filename={self.filename!r}, attributes=0x{self.attributes:08X})"
        )


class Everything3Pipe:
    """A connected Everything3 IPC client.

    Use ``Everything3(instance_name).connect()`` or the context manager.
    The Everything 1.5 alpha instance is named ``"1.5a"``.
    """

    def __init__(self, instance_name=None):
        self._client = Client(instance_name)

    # -- connection management ---------------------------------------------

    def connect(self):
        self._client.connect()
        return self

    def close(self):
        self._client.close()

    def __enter__(self):
        return self.connect()

    def __exit__(self, exc_type, exc, tb):
        self.close()

    @property
    def pipe_name(self):
        return self._client.pipe_name

    # -- version info ------------------------------------------------------

    def get_ipc_pipe_version(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_IPC_PIPE_VERSION)

    def get_major_version(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_MAJOR_VERSION)

    def get_minor_version(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_MINOR_VERSION)

    def get_revision(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_REVISION)

    def get_build_number(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_BUILD_NUMBER)

    def get_target_machine(self):
        return self._client.ioctrl_dword(constants.COMMAND_GET_TARGET_MACHINE)

    def get_version_string(self):
        return (
            f"{self.get_major_version()}.{self.get_minor_version()}.{self.get_revision()}"
            f".{self.get_build_number()}"
        )

    # -- database / properties ---------------------------------------------

    def is_db_loaded(self):
        return bool(self._client.ioctrl_dword(constants.COMMAND_IS_DB_LOADED))

    def is_indexing(self):
        """Gibt zurück, ob Everything gerade indexiert.

        Das Everything3-IPC-Protokoll stellt kein eigenes
        ``IS_INDEXING``-Kommando bereit. Als Indikator wird
        :meth:`is_db_loaded` verwendet: Ist die Datenbank noch nicht geladen,
        baut Everything den Index gerade auf (oder startet erst). Ist sie
        geladen, ist Everything bereit für Suchanfragen.

        Returns:
            ``True``, wenn die Datenbank noch nicht geladen ist (Everything
            indexiert wahrscheinlich); ``False``, wenn Everything bereit ist.
        """
        return not self.is_db_loaded()

    def is_property_indexed(self, property_id):
        return bool(
            self._client.ioctrl_dword(
                constants.COMMAND_IS_PROPERTY_INDEXED, struct.pack("<I", property_id)
            )
        )

    def is_property_fast_sort(self, property_id):
        return bool(
            self._client.ioctrl_dword(
                constants.COMMAND_IS_PROPERTY_FAST_SORT, struct.pack("<I", property_id)
            )
        )

    def find_property_from_name(self, canonical_name):
        """Return the property id for a canonical name (raises if not found)."""
        return self._client.ioctrl_dword(
            constants.COMMAND_FIND_PROPERTY_FROM_NAME, canonical_name.encode("utf-8")
        )

    def get_property_name(self, property_id):
        return self._client.ioctrl_string(
            constants.COMMAND_GET_PROPERTY_NAME, struct.pack("<I", property_id)
        )

    def get_property_canonical_name(self, property_id):
        return self._client.ioctrl_string(
            constants.COMMAND_GET_PROPERTY_CANONICAL_NAME,
            struct.pack("<I", property_id),
        )

    def get_property_type(self, property_id):
        return self._client.ioctrl_dword(
            constants.COMMAND_GET_PROPERTY_TYPE, struct.pack("<I", property_id)
        )

    def is_property_right_aligned(self, property_id):
        return bool(
            self._client.ioctrl_dword(
                constants.COMMAND_IS_PROPERTY_RIGHT_ALIGNED,
                struct.pack("<I", property_id),
            )
        )

    def is_property_sort_descending(self, property_id):
        return bool(
            self._client.ioctrl_dword(
                constants.COMMAND_IS_PROPERTY_SORT_DESCENDING,
                struct.pack("<I", property_id),
            )
        )

    def get_property_default_width(self, property_id):
        return self._client.ioctrl_dword(
            constants.COMMAND_GET_PROPERTY_DEFAULT_WIDTH, struct.pack("<I", property_id)
        )

    # -- search ------------------------------------------------------------

    def search(self, search_state):
        return search(self._client, search_state, constants.COMMAND_SEARCH)

    def search_dicts(self, search_state):
        """Search and return only the results as a list of plain dicts.

        Each dict maps a requested property id to its value (strings decoded,
        other values as native Python types). Counts and other ResultList
        metadata are discarded. Uses a direct parser that skips building
        ResultItem/PString objects.
        """
        stream = self._client.ioctrl_stream(
            constants.COMMAND_SEARCH, search_state.encode(), threaded=True
        )
        return parse_result_dicts(stream)

    def iter_dicts(self, search_state, batch_size=65536):
        """Yield search results as plain dicts, one per result, in batches.

        The server is queried in viewport slices of *batch_size* rows, so only
        one batch is in memory at a time. The total result count is taken from
        the first response; the caller's SearchState is left unchanged.
        """
        state = SearchState()
        state.search_text = search_state.search_text
        state.search_flags = search_state.search_flags
        state.sort_list = list(search_state.sort_list)
        state.property_requests = list(search_state.property_requests)
        state.viewport_offset = 0
        state.viewport_count = batch_size

        total = None
        while True:
            stream = self._client.ioctrl_stream(
                constants.COMMAND_SEARCH, state.encode(), threaded=True
            )
            count, rows = parse_result_dicts_with_count(stream)
            if total is None:
                total = count
            for row in rows:
                yield row
            if state.viewport_offset + len(rows) >= total or not rows:
                break
            state.viewport_offset += len(rows)

    def count_results(self, search_state=None, search_text=None):
        """Run a search and return only the total number of results.

        Either pass a SearchState or a plain search text (e.g. ``"*.txt"``).
        Returns the sum of folder and file result counts without fetching or
        parsing the result rows: the request uses a zero-item viewport, so the
        server sends only the header counts.
        """
        if isinstance(search_state, str):
            search_text = search_state
            search_state = None
        if search_text is not None:
            count_state = SearchState()
            count_state.set_search_text(search_text)
        else:
            count_state = SearchState()
            count_state.search_text = search_state.search_text
            count_state.search_flags = search_state.search_flags
        count_state.viewport_offset = 0
        count_state.viewport_count = 0
        result_list = search(self._client, count_state, constants.COMMAND_SEARCH)
        return result_list.folder_result_count + result_list.file_result_count

    def get_results(self, search_state):
        return search(self._client, search_state, constants.COMMAND_GET_RESULTS)

    def sort(self, search_state):
        return search(self._client, search_state, constants.COMMAND_SORT)

    # -- result change -----------------------------------------------------

    def is_result_change(self):
        return struct.unpack(
            "<H", self._client.ioctrl(constants.COMMAND_IS_RESULT_CHANGE, out_size=2)
        )[0]

    def wait_for_result_change(self):
        """Block until the result change journal advances; returns the change id."""
        return self._client.ioctrl_dword(constants.COMMAND_WAIT_FOR_RESULT_CHANGE)

    # -- run count ---------------------------------------------------------

    def get_run_count(self, filename):
        return self._client.ioctrl_dword(
            constants.COMMAND_GET_RUN_COUNT, filename.encode("utf-8")
        )

    def set_run_count(self, filename, run_count):
        self._client.ioctrl(
            constants.COMMAND_SET_RUN_COUNT,
            filename.encode("utf-8") + struct.pack("<I", run_count),
        )

    def inc_run_count(self, filename):
        return self._client.ioctrl_dword(
            constants.COMMAND_INC_RUN_COUNT, filename.encode("utf-8")
        )

    # -- folder / file info -------------------------------------------------

    def get_folder_size(self, filename):
        """Return the folder size or 0xFFFFFFFFFFFFFFFF if not indexed."""
        return struct.unpack(
            "<Q",
            self._client.ioctrl(
                constants.COMMAND_GET_FOLDER_SIZE, filename.encode("utf-8"), out_size=8
            ),
        )[0]

    def get_file_attributes(self, filename):
        return self._client.ioctrl_dword(
            constants.COMMAND_GET_FILE_ATTRIBUTES, filename.encode("utf-8")
        )

    def get_file_attributes_ex(self, filename):
        """Return FindData (WIN32_FIND_DATA equivalent) for a filename."""
        raw = self._client.ioctrl(
            constants.COMMAND_GET_FILE_ATTRIBUTES_EX, filename.encode("utf-8")
        )
        if len(raw) < 36:
            raise errors.Everything3Error(
                errors.ERROR_BAD_RESPONSE, "short WIN32_FIND_DATA response"
            )
        date_created, date_accessed, date_modified, size, attributes = (
            struct.unpack_from("<QQQQI", raw, 0)
        )
        name = raw[36:].decode("utf-8", "replace")
        return FindData(
            date_created, date_accessed, date_modified, size, attributes, name
        )

    def find_first_file(self, filename):
        """Return a list of FindData for a wildcard filename search, or [].

        Mirrors Everything3_FindFirstFileW / Everything3_FindNextFileW: the
        whole directory snapshot is read eagerly.
        """
        self._client.send(
            constants.COMMAND_GET_FIND_FIRST_FILE, filename.encode("utf-8")
        )
        data = bytearray()
        while True:
            code, chunk = self._client._recv_chunk()
            data.extend(chunk)
            if code == constants.RESPONSE_OK:
                break

        results = []
        off = 0
        while off + 36 <= len(data):
            date_created, date_accessed, date_modified, size, attributes = (
                struct.unpack_from("<QQQQI", data, off)
            )
            off += 36
            name_len = _read_vlq_from(data, off)
            off = name_len[1]
            name = data[off : off + name_len[0]].decode("utf-8", "replace")
            off += name_len[0]
            results.append(
                FindData(
                    date_created, date_accessed, date_modified, size, attributes, name
                )
            )
        return results

    # -- journal -----------------------------------------------------------

    def get_journal_info(self):
        raw = self._client.ioctrl(constants.COMMAND_GET_JOURNAL_INFO, out_size=40)
        journal_id, first_item_index, next_item_index, size, max_size = struct.unpack(
            "<QQQQQ", raw
        )
        return JournalInfo(
            journal_id, first_item_index, next_item_index, size, max_size
        )

    def read_journal(self, journal_id, change_id, flags, callback):
        """Read the index journal forever, invoking ``callback(change)``.

        *callback* receives a JournalChange and should return True to keep
        reading or False to cancel (which raises Everything3Error
        ERROR_CANCELLED). Change ids, timestamps, dates, sizes and attributes
        are only gathered for the requested *flags* (READ_JOURNAL_FLAG_*).
        """
        request = _READ_JOURNAL_REQUEST.pack(journal_id, change_id, flags)
        stream = self._client.ioctrl_stream(constants.COMMAND_READ_JOURNAL, request)
        while True:
            change = self._read_journal_change(stream, journal_id, flags)
            if stream.error_code:
                raise errors.Everything3Error(stream.error_code)
            if not callback(change):
                raise errors.Everything3Error(
                    errors.ERROR_CANCELLED, "journal read cancelled"
                )

    @staticmethod
    def _read_journal_change(stream, journal_id, flags):
        change = JournalChange(journal_id, stream.read_byte())
        if flags & constants.READ_JOURNAL_FLAG_CHANGE_ID:
            change.change_id = stream.read_uint64()
        if flags & constants.READ_JOURNAL_FLAG_TIMESTAMP:
            change.timestamp = stream.read_uint64()
        if flags & constants.READ_JOURNAL_FLAG_SOURCE_TIMESTAMP:
            change.source_timestamp = stream.read_uint64()
        if flags & constants.READ_JOURNAL_FLAG_OLD_PARENT_DATE_MODIFIED:
            change.old_parent_date_modified = stream.read_uint64()
        if flags & constants.READ_JOURNAL_FLAG_OLD_PATH:
            change.old_path = stream.read_utf8_string().text()
        if flags & constants.READ_JOURNAL_FLAG_OLD_NAME:
            change.old_name = stream.read_utf8_string().text()

        is_file_type = change.type in (
            constants.JOURNAL_CHANGE_TYPE_FILE_CREATE,
            constants.JOURNAL_CHANGE_TYPE_FILE_MODIFY,
            constants.JOURNAL_CHANGE_TYPE_FILE_RENAME,
            constants.JOURNAL_CHANGE_TYPE_FILE_MOVE,
        )
        is_file_or_folder_modify_type = change.type in (
            constants.JOURNAL_CHANGE_TYPE_FILE_CREATE,
            constants.JOURNAL_CHANGE_TYPE_FILE_MODIFY,
            constants.JOURNAL_CHANGE_TYPE_FILE_RENAME,
            constants.JOURNAL_CHANGE_TYPE_FILE_MOVE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_CREATE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_MODIFY,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_RENAME,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_MOVE,
        )

        if is_file_or_folder_modify_type:
            if is_file_type and (flags & constants.READ_JOURNAL_FLAG_SIZE):
                change.size = stream.read_uint64()
            if flags & constants.READ_JOURNAL_FLAG_DATE_CREATED:
                change.date_created = stream.read_uint64()
            if flags & constants.READ_JOURNAL_FLAG_DATE_MODIFIED:
                change.date_modified = stream.read_uint64()
            if flags & constants.READ_JOURNAL_FLAG_DATE_ACCESSED:
                change.date_accessed = stream.read_uint64()
            if flags & constants.READ_JOURNAL_FLAG_ATTRIBUTES:
                change.attributes = stream.read_dword()

        if change.type in (
            constants.JOURNAL_CHANGE_TYPE_FILE_RENAME,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_RENAME,
        ):
            if flags & constants.READ_JOURNAL_FLAG_NEW_NAME:
                change.new_name = stream.read_utf8_string().text()
        elif change.type in (
            constants.JOURNAL_CHANGE_TYPE_FILE_MOVE,
            constants.JOURNAL_CHANGE_TYPE_FOLDER_MOVE,
        ):
            if flags & constants.READ_JOURNAL_FLAG_NEW_PARENT_DATE_MODIFIED:
                change.new_parent_date_modified = stream.read_uint64()
            if flags & constants.READ_JOURNAL_FLAG_NEW_PATH:
                change.new_path = stream.read_utf8_string().text()
            if flags & constants.READ_JOURNAL_FLAG_NEW_NAME:
                change.new_name = stream.read_utf8_string().text()

        # Fix the FILE_ATTRIBUTE_DIRECTORY bit, like the C SDK.
        if change.is_folder_change:
            change.attributes |= constants.FILE_ATTRIBUTE_DIRECTORY
        else:
            change.attributes &= ~constants.FILE_ATTRIBUTE_DIRECTORY

        return change


def _read_vlq_from(buf, off):
    """Read a VLQ length from a bytes buffer starting at *off*.

    Returns (value, new_offset). Mirrors decode_len_vlq but raises on
    truncated data.
    """
    first = buf[off]
    off += 1
    if first < 0xFF:
        return first, off
    value = 0xFF
    word = struct.unpack_from("<H", buf, off)[0]
    off += 2
    if word < 0xFFFF:
        return value + word, off
    value += 0xFFFF
    dword = struct.unpack_from("<I", buf, off)[0]
    off += 4
    if dword < 0xFFFFFFFF:
        return value + dword, off
    value += 0xFFFFFFFF
    qword = struct.unpack_from("<Q", buf, off)[0]
    off += 8
    return value + qword, off


def connect(instance_name=None):
    """Convenience: connect and return an Everything3 client."""
    return Everything3Pipe(instance_name).connect()


# Alias für Abwärtskompatibilität (historischer Name aus der SDK-Doku).
Everything3 = Everything3Pipe
