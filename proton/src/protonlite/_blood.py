"""Private ABI for deterministic operations. No sessions, keys or network I/O."""

import ctypes
import json
import sys
from pathlib import Path

_LIMIT = 8 * 1024 * 1024
_path = Path(__file__).with_name("_proton_blood" + (".dylib" if sys.platform == "darwin" else ".so"))
_library = None
if _path.is_file():
    # Load only the colocated build. A broken installed library must fail closed.
    _library = ctypes.CDLL(str(_path))
    _invoke = _library.vultimail_proton_call
    _invoke.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    _invoke.restype = ctypes.c_uint64
    _library.blood_last_trap_code.argtypes = ()
    _library.blood_last_trap_code.restype = ctypes.c_int32


def available():
    return _library is not None


def call(op, **kwargs):
    if not available():
        raise RuntimeError("Missing Proton Blood library")
    payload = json.dumps(
        {"op": op, "args": kwargs}, allow_nan=False, ensure_ascii=False, separators=(",", ":")
    ).encode()
    if len(payload) > _LIMIT:
        raise ValueError("Operation too large")
    capacity = min(_LIMIT, max(512, len(payload)))
    for _ in range(2):
        out = ctypes.create_string_buffer(capacity)
        size = _invoke(payload, len(payload), out, capacity)
        if _library.blood_last_trap_code():
            raise RuntimeError("Native operation failed")
        if not 0 < size <= _LIMIT:
            raise ValueError("Invalid operation or input")
        if size <= capacity:
            return json.loads(out[:size])
        capacity = size
    raise RuntimeError("Unstable native result")
