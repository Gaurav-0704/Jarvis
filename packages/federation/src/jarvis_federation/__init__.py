"""Federation between independently hosted assistants (Phase 10, ADR 0034).

Pure code, no database and no network: identity keys (:mod:`.keys`), the
end-to-end envelope (:mod:`.envelope`) and the public agent card
(:mod:`.card`). The core stores keys sealed and serves the card; only the
executor ever sends.
"""

from __future__ import annotations

__version__ = "0.0.1"
