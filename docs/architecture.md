# Architecture and data boundaries

```mermaid
flowchart TD
    Data["Fixtures, licensed imports and public feeds"] --> History["Market store and provenance"]
    History --> Research["Indicators, replay, backtests and experiments"]
    Research --> Planner["Signal planner and preset validation"]
    Planner --> Terminal["TradeBot visual workspace"]
    Planner --> Companion["Scoped companion feed"]
    Terminal --> Approval["Explicit simulation confirmation"]
    Approval --> Ledger["Local paper ledger and outcomes"]
```

The Python application opens three SQLite files for market data, session and research records, and paper accounting. The ledger performs reservations, fills and event appends in a single transaction. Order intents have owner-scoped idempotency keys. A wallet's first order pins it to the demo tape or to a replay clock. The replay clock advances monotonically across the wallet, so proceeds recorded later in the simulation cannot fund an earlier order.

Every market selection uses the full instrument identity. DEX identities include chain and contract. The store rejects conflicting corrections under the same identity and retains the hash and origin of each import. Research accepts closed candles through the requested observation time. Demo timeframes contain independently generated fixtures.

A stored signal snapshot records its settings version. Changing a filter creates a settings version. Repeat validation of the same preset returns the original receipt. The receipt acknowledges API validation. Actual chart rendering is performed by the client.

The signal planner can evaluate a server-owned approved model and a separately verified quote. The public API creates chronological experiments and never promotes their artifacts. Native feeds require per-install hashed bearer credentials, match instrument, timeframe and tick resolution, and return no overlay when eligibility is missing. Companion code performs chart operations. The workspace's only order handler calls the local paper store.

For a consistent backup, stop writes and use SQLite backup tooling on the three data files. Preserve the session store with portfolio data so existing browser identities still resolve after restore.
