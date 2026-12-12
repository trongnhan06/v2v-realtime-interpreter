"""Core building blocks shared by every module of the Python AI Engine Sidecar.

The package stays import-light on purpose: importing ``app.core`` loads only
this documentation. Import the individual modules (``config``, ``schemas``,
``logging_utils``, ``telemetry``) explicitly where they are used, so optional
native dependencies such as ``pynvml`` are never loaded as a side effect.
"""
