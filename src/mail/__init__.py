"""Mail: the interface that the app, the agent and other software call, and
the mail server behind it, which talks to the mail providers.

Callers import ``src.mail.interface`` and ``src.mail.contract``. Only the
interface imports ``src.mail.server``.
"""
