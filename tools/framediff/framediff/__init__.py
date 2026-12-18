"""framediff: compare GPU output between runs. See crates/framediff/README.md and docs/framediff/FORMAT.md."""
import os as _os
import sys as _sys

__version__ = "0.1.0"
# In a checkout of the monorepo the shared tool modules (mpk_config, mpk_digest, mpk_exit) are in tools/lib.
_lib = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "..", "lib")
if _os.path.isdir(_lib) and _lib not in _sys.path:
    _sys.path.append(_lib)
