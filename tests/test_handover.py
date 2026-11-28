"""Discover the handover/recheck rehearsal cases under the tests package.

The runnable script lives at the repository root as ``handover_cases.py`` so it
can be executed on its own; this module makes the same cases part of the
regular unittest regression that ``check_project.py`` runs.
"""

from handover_cases import TestHandover  # noqa: F401
