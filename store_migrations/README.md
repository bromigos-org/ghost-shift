# Store migrations, sanitized

Copies of the session store's migrations (`sessions/migrations/`) whose comments
named the engine's original business. Each holds the same SQL as the store's
file of the same name, byte for byte; only words inside its `--` and `/* */`
comments differ. Made by the engine's public build (`scripts/public_tree.py`),
never written by hand.
