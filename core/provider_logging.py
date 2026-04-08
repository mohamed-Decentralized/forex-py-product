import logging


provider_logger = logging.getLogger("alpharive.providers")


def log_provider_error(provider: str, route_target: str, venue: str, status: str, request_id: str, detail: str):
    provider_logger.error(
        "provider_request_failed provider=%s route_target=%s venue=%s status=%s request_id=%s detail=%s",
        provider or "UNKNOWN",
        route_target or "UNKNOWN",
        venue or "UNKNOWN",
        status or "error",
        request_id or "n/a",
        detail or "Unknown provider failure"
    )
