---
status: accepted
---

# Vault v2 Schema (`signal_events`) and Test-Enforced Cross-Runtime Parity Contract

Satori's local memory vault is implemented in both Python (`scripts/satori_memory.py`) and Node.js (`satori-web/src/vault.js`). For `v6.8.0` (`PRAGMA user_version = 2`), we chose to keep `scripts/satori_memory.py` as a self-contained single-file stdlib script (with an internal pure `Vault` class separated from a thin CLI adapter) and enforce byte-level behavioral parity via a declarative `contracts/vault-contract.json` + shared golden fixtures (`tests/fixtures/vault-golden.json`) executed by both `pytest` and `node --test`, rather than loading `vault-contract.json` at runtime. We also added a `signal_events` deduplication table (`idempotency_key TEXT PRIMARY KEY`, `signal_id` with `ON DELETE CASCADE`, `created_at` — zero plaintext) so `log-signal` retries are idempotent (`replay: "safe"`) while preserving T3 secure deletion.

## Considered Options

- **Runtime-loaded `vault-contract.json`**: Eliminates constant duplication in source, but breaks `scripts/satori_memory.py`'s standalone single-file portability when copied or run outside the repository.
- **Separate `graduation_events` table**: Keeps `signals.layer` at 4 values, but fragments `forget`, FTS5 search, `review`, and `status` across two tables; adding `'graduation'` to `signals.layer` keeps every operation uniform.

## Consequences

- `scripts/satori_memory.py` and `satori-web/src/vault.js` intentionally mirror contract constants in source; CI parity tests against `contracts/vault-contract.json` and `tests/fixtures/vault-golden.json` are the authoritative drift gate.
- Existing v1 vaults (`PRAGMA user_version < 2`) require an idempotent `migrate-schema` conversion (with timestamped `0600` `.bak` backup): CLI allows read-only inspection (`migration_required: true`) and gates writes behind `migrate-schema`, while SatoriWeb runs the same `.bak` + atomic migration automatically on first open.
