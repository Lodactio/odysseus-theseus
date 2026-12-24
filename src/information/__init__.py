"""Information and state contract: what an item is, whether it is current, who may see it.

See docs/theseus/decisions/0006-information-contract.md. This package uses only
the standard library, so ``src/execution/`` and ``src/context/`` can import it.
Each store keeps its own data and answers in these types.
"""
