"""Python port of the Everything3 SDK.

A dependency-free ctypes client for the Everything 1.5 IPC protocol. Talks to
the Everything search engine over the ``\\\\.\\PIPE\\Everything IPC`` named
pipe. Tested against the wire format in the C SDK (Everything3.c / Everything3.h).

Modules:

* ``constants`` - protocol and property id constants.
* ``errors``   - Everything3 error codes and exceptions.
* ``util``     - VLQ encoding, pstrings, chunked response streams.
* ``client``   - named-pipe transport (ctypes).
* ``search``   - search state, request encoding, result list parsing.
* ``api``      - high-level Everything3 client.

Example:

    from everything3 import Everything3, SearchState, constants

    with Everything3("1.5a") as everything:
        state = SearchState()
        state.set_search_text("python")
        state.add_property_request(constants.PROPERTY_ID_PATH)
        results = everything.search(state)
        for item in results.items:
            print(item.properties[constants.PROPERTY_ID_PATH].text())
"""

from . import client, constants, errors, search, util
from .api import (
    Everything3,
    Everything3Pipe,
    FindData,
    JournalChange,
    JournalInfo,
    connect,
)
from .batcher import Batch, CountBatcher
from .client import build_pipe_name, escape_instance_name
from .errors import (
    ERROR_BAD_RESPONSE,
    ERROR_CANCELLED,
    ERROR_DISCONNECTED,
    ERROR_INSUFFICIENT_BUFFER,
    ERROR_INVALID_COMMAND,
    ERROR_INVALID_PARAMETER,
    ERROR_INVALID_PROPERTY_VALUE_TYPE,
    ERROR_IPC_PIPE_NOT_FOUND,
    ERROR_OUT_OF_MEMORY,
    ERROR_PROPERTY_NOT_FOUND,
    ERROR_SERVER,
    ERROR_SHUTDOWN,
    OK,
    Everything3Error,
    error_name,
)
from .search import (
    PropertyRequestInfo,
    PropVariant,
    ResultItem,
    ResultList,
    SearchPropertyRequest,
    SearchSort,
    SearchState,
)
from .util import PString

__version__ = "0.1.0"

__all__ = [
    "ERROR_BAD_RESPONSE",
    "ERROR_CANCELLED",
    "ERROR_DISCONNECTED",
    "ERROR_INSUFFICIENT_BUFFER",
    "ERROR_INVALID_COMMAND",
    "ERROR_INVALID_PARAMETER",
    "ERROR_INVALID_PROPERTY_VALUE_TYPE",
    "ERROR_IPC_PIPE_NOT_FOUND",
    "ERROR_OUT_OF_MEMORY",
    "ERROR_PROPERTY_NOT_FOUND",
    "ERROR_SERVER",
    "ERROR_SHUTDOWN",
    "OK",
    "Batch",
    "CountBatcher",
    "Everything3",
    "Everything3Error",
    "FindData",
    "JournalChange",
    "JournalInfo",
    "PString",
    "PropVariant",
    "PropertyRequestInfo",
    "ResultItem",
    "ResultList",
    "SearchPropertyRequest",
    "SearchSort",
    "SearchState",
    "build_pipe_name",
    "client",
    "connect",
    "constants",
    "error_name",
    "errors",
    "escape_instance_name",
    "search",
    "util",
]
