"""What a destination is told of time when it ranks. The searches' own schemas: `search_v2.py`."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class AirweaveTemporalConfig(BaseModel):
    """Destination-agnostic temporal relevance configuration.

    This configuration is translated to destination-specific formats:
    - Qdrant: DecayConfig with linear decay
    - Vespa: Freshness ranking function (future implementation)

    The TemporalRelevance operation dynamically computes these values by analyzing
    the actual timestamp distribution in the collection.
    """

    weight: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="Weight of temporal relevance in final ranking (0-1)",
    )
    reference_field: str = Field(
        default="updated_at",
        description="Timestamp field to use for temporal relevance calculation",
    )
    target_datetime: Optional[datetime] = Field(
        default=None,
        description=(
            "Reference point for decay calculation. When set dynamically by "
            "TemporalRelevance operation, this is the newest timestamp in the collection. "
            "If None, destinations should use datetime.now()."
        ),
    )
    scale_seconds: Optional[float] = Field(
        default=None,
        description=(
            "Time scale for decay in seconds. When set dynamically by TemporalRelevance "
            "operation, this is the full time span from oldest to newest document. "
            "If None, destinations should use a sensible default (e.g., 7 days)."
        ),
    )
    decay_scale: Optional[str] = Field(
        default=None,
        description=(
            "DEPRECATED: Use scale_seconds instead. "
            "Time scale as string (e.g., '7d' for 7 days). Only used if scale_seconds is None."
        ),
    )
