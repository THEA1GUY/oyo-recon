"""Luxeron Recon — bank-statement / cashbook reconciliation.

A multi-tenant product: every client-specific detail (organisation name,
currency, country, vocabulary) comes from configuration or the data, never
from code. See config.Settings for the tenant identity block.

Foundation is plain deterministic code (parsing + exact math). The AI layer
(OpenAI) plugs in on top for judgment-only tasks: plan generation, fuzzy
matching of leftovers, and plain-English narration. Golden rule throughout:
AI proposes, code checks, human approves — the AI never decides the numbers.
"""

__version__ = "0.1.0"
