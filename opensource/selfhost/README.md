# invstbot-selfhost

Minimal self-hosted InvstBot: API + web UI on the L1 harness, with fictional
mock market data. Bring your own model key, or start with the keyless demo model.

See [../docs/SELF-HOST.md](../docs/SELF-HOST.md) for setup, configuration and
the market-data contract.

```bash
cp .env.example .env    # set INVSTBOT_SECRET_KEY
docker compose up --build
# http://localhost:8000
```

Without Docker:

```bash
pip install ../packages/invstbot-contracts ../packages/invstbot-toolbus "../packages/invstbot-harness[openai]" -e ".[test]"
INVSTBOT_DEV=1 invstbot-selfhost serve      # SQLite, in-process mock data
pytest tests
```
