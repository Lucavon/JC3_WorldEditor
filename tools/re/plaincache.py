"""Cache files that hold plain data only: numbers, text, bytes, lists, tuples, sets, dicts and numpy arrays of numbers.

They lie in a project's build folder, so what is in one must not be trusted: a normal pickle can run any code while it is read. `load`
refuses every class and function a pickle can name except the two makers below, which only turn bytes into numbers. A file it cannot read
is a cache miss, also one from before 1.0.2 that holds arrays."""
import os
import pickle

import numpy as np

KINDS = "biufcSU"            # dtypes that are bytes and nothing else (no objects, no records)


def _array(dtype, shape, data):
    dt = np.dtype(dtype)
    if dt.kind not in KINDS:
        raise pickle.UnpicklingError("dtype %r" % (dtype,))
    return np.frombuffer(data, dt).reshape(shape).copy()


def _scalar(dtype, data):
    return _array(dtype, (1,), data)[0]


_MAKERS = {f.__name__: f for f in (_array, _scalar)}


class _Pickler(pickle.Pickler):
    def reducer_override(self, o):
        if any(o is f for f in _MAKERS.values()):
            return NotImplemented
        if type(o) is np.ndarray and o.dtype.kind in KINDS:
            return _array, (o.dtype.str, o.shape, o.tobytes())
        if isinstance(o, np.generic) and o.dtype.kind in KINDS:
            return _scalar, (o.dtype.str, o.tobytes())
        raise pickle.PicklingError("%s is not plain data" % type(o).__name__)


class _Unpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if module == __name__ and name in _MAKERS:
            return _MAKERS[name]
        raise pickle.UnpicklingError("%s.%s is not plain data" % (module, name))


def load(path):
    """What `save` wrote, or None (no such file, not readable, not plain data)."""
    try:
        with open(path, "rb") as f:
            return _Unpickler(f).load()
    except Exception:                                    # a damaged pickle raises nearly anything; the caller works it out again
        return None


def save(path, obj):
    """Writes the file whole or not at all. Something that is not plain data is not cached (a line says so), never an error."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "wb") as f:
            _Pickler(f, protocol=pickle.HIGHEST_PROTOCOL).dump(obj)
        os.replace(tmp, path)
    except pickle.PicklingError as e:
        os.remove(tmp)
        print("not cached: %s: %s" % (os.path.basename(path), e))
