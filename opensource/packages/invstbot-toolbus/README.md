# invstbot-toolbus

The single path from a model tool call to a handler. For every call, in order:

1. the tool is registered;
2. it is visible under the run's `ToolPolicy` (access kinds, name patterns, external);
3. the approval decision (`allow` / `ask` / `deny`) from the `ApprovalProfile`,
   the surface (unattended surfaces refuse instead of asking) and the trigger
   (externally triggered runs never execute write tools);
4. arguments validate against the tool's JSON Schema; model-supplied `_private`
   keys are dropped — handlers read identity from the trusted `ToolContext`;
5. the handler runs under the tighter of the tool and surface timeouts, and
   stops when the run is cancelled;
6. output is serialized, redacted (patterns + registered secret literals) and
   truncated;
7. an audit record is written (tool, decision, outcome, argument *names* only).

`ToolBus.invoke` never raises: failures come back as a `ToolResult` with an
`error_code`.

```python
from invstbot_toolbus import ToolRegistry, ToolBus, ToolContext, object_schema

registry = ToolRegistry()

@registry.tool("quote", "Latest price", object_schema({"symbol": {"type": "string"}}, ["symbol"]))
async def quote(args, ctx):
    return {"symbol": args["symbol"], "price": 1.0}

bus = ToolBus(registry)
```
