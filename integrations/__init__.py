"""External integrations for the running coach agent. Import from the submodules."""

# Registers the firestore:// session scheme with ADK's service registry. Do not remove.
from . import session_service  # noqa: F401
