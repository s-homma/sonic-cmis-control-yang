"""Request correlation shared by the protocol adapters and Platform API wrappers."""

from contextvars import ContextVar

REQUEST_ID = ContextVar("cmis_request_id", default="-")
