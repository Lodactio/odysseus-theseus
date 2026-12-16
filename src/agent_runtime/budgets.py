"""Agent execution limits shared by settings and the HTTP and runtime layers."""

# Ordinary agent turns have a finite default. The configurable range also
# applies to explicit round budgets received from unattended native clients.
DEFAULT_AGENT_ROUNDS = 20
MIN_AGENT_ROUNDS = 1
MAX_CONFIGURABLE_AGENT_ROUNDS = 200

# Interactive terminal turns use their own ceiling. Workspace coding turns
# can use progress-based stopping instead.
TUI_INTERACTIVE_AGENT_ROUND_CAP = 20

# Unattended native requests can bound generation independently of the UI preset.
MIN_NATIVE_OUTPUT_TOKENS = 256
MAX_NATIVE_OUTPUT_TOKENS = 32_768
