"""The app for tests that sign in more often than a person may (LiveApp's ``module``)."""
from src.rate_limiter import RateLimiter

RateLimiter.check = lambda _self, _key: True

from app import app  # noqa: E402,F401
