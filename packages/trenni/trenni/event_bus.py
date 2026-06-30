"""Re-export shim: event_bus has moved to palimpsest.job.event_bus.

Import from this module is equivalent to importing from palimpsest.job.event_bus.
Kept here so tests that reference trenni.event_bus continue to resolve without
rewriting every import site.
"""

from palimpsest.job.event_bus import (  # noqa: F401
    Plane,
    LINEAGE_EVENT_TYPES,
    classify_plane,
    Sink,
    JsonlSink,
    ControlHandler,
    EventBus,
)
