# SPDX-License-Identifier: GPL-3.0-or-later
"""Compatibility alias for MaxAsset's dedicated native V-Ray importer.

The implementation lives in :mod:`MaxAsset.vray_native_import`.  Replacing
this module entry with the implementation module keeps older scripts that
import ``MaxAsset.vray_integration`` working, including code that temporarily
patches a builder function for diagnostics.
"""

from __future__ import annotations

import sys

from . import vray_native_import as _native_import


sys.modules[__name__] = _native_import
