# TradeBot AI

- Preserve the paper-only accounting boundary. Simulated orders require explicit user confirmation and must settle locally. External integrations may read market data and apply visual chart settings through documented host capabilities.
- Keep fixed-point prices and quantities as decimal strings at API boundaries. A bar timestamp denotes its close in UTC epoch seconds.
- Keep synthetic fixtures, historical imports and current quotes distinguishable in all exposed data and tests. Evaluate research at an explicit observation cursor.
- Use `PYTHONPATH=apps/api python -m unittest discover -s tests -v` for backend verification.
- In `apps/web`, run `npm test`, `npm run typecheck` and `npm run build`.
- In documents and review, distinguish mocked host acceptance from native desktop verification.
