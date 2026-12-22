"""Import shim for the generated gRPC code.

The generated modules import each other as ``sc.game.telemetry.v1``, so the
``_gen`` folder must be on ``sys.path``.
"""

from __future__ import annotations

import pathlib
import sys

_GEN = pathlib.Path(__file__).resolve().parent / "_gen"
if str(_GEN) not in sys.path:
    sys.path.insert(0, str(_GEN))

from sc.game.telemetry.v1 import api_pb2, api_pb2_grpc, types_pb2  # noqa: E402

__all__ = ["api_pb2", "api_pb2_grpc", "types_pb2"]
