"""The clinic's tools (tools.py: models and registry; booking.py, search.py, policy.py, ... behind it).

tools.py is loaded first whatever module of the package is imported: its registry imports booking.py, and booking.py,
search.py and policy.py import tools.py, so starting anywhere else would meet a half-loaded module."""

from . import tools  # noqa: F401
