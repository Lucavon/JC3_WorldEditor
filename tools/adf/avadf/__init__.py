"""Reader/writer for Avalanche Data Format (ADF v4) files, as used by Just Cause 3."""
from .container import AdfError, AdfFile, Instance
from .hashing import hashlittle
from .types import BUILTINS, Kind, TypeDef, TypeLibrary
from .values import Array, NaN32, Ptr, Str, Struct, decode_instance, encode_instances

__version__ = "0.1.0"


def load(path_or_bytes):
    """Load an ADF file from a path or bytes."""
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        return AdfFile.from_bytes(path_or_bytes)
    return AdfFile.load(path_or_bytes)


def roundtrip(data, lib=None):
    """Decode every instance to values and encode it again. Returns the new file bytes."""
    adf = AdfFile.from_bytes(data)
    lib = lib or adf.type_library()
    values = [decode_instance(adf, inst, lib) for inst in adf.instances]
    encode_instances(adf, values, lib)
    return adf.to_bytes()
