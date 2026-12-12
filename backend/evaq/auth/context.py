"""The signed-in user for the request being handled (None when sign-in is off)."""
from contextvars import ContextVar
from typing import Optional

current_user: ContextVar[Optional[dict]] = ContextVar("evaq_current_user", default=None)
