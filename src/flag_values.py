"""Accepted spellings for boolean flags in env vars, query params and tool args.

Single owner for the truthy and falsy word sets that call sites compare a
lower-cased string against. The sets are not uniform today: some flags accept
"on"/"off" and others do not, one accepts "y", and two tool arguments also
accept "enable"/"enabled". Each set in use has its own name here so the
difference is visible. Merging them would change which values a flag accepts,
which is a behavior change and needs an explicit decision.
"""

TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
FALSY_VALUES = frozenset({"0", "false", "no", "off"})

TRUTHY_VALUES_WITHOUT_ON = frozenset({"1", "true", "yes"})
FALSY_VALUES_WITHOUT_OFF = frozenset({"0", "false", "no"})
TRUTHY_VALUES_WITH_Y = frozenset({"1", "true", "yes", "y"})
TRUTHY_VALUES_WITH_ENABLE = frozenset({"1", "true", "yes", "on", "enable", "enabled"})
