"""Job-control layer: the unit (palimpsest) side of the I/O boundary.

The host-side half of one scriptio: the event pipeline (event_bus, event_log)
and the unit I/O boundary (local_process_backend) that launches a scriptio
subprocess, drains its events off the pipe, and persists them. The orchestrator
(trenni) drives units through this boundary; it does not own it.
"""
