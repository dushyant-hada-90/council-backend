"""Health check endpoint for load balancers and deploy probes.
Returns status and UTC timestamp; no auth required.
"""

from datetime import UTC, datetime

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now(UTC).isoformat()}
