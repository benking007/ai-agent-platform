# invstbot-harness

A thin agent harness: one lifecycle for every run, whatever strategy does the work.

```
Harness.start(RunSpec)
  → StrategyRegistry.select(surface / spec.strategy)
  → ProviderResolver: explicit model_ref > bot binding > account default > platform default
  → CapacityGovernor slot (surface × stage × backend)
  → Strategy.run(runtime)  — runtime loop: LLM ↔ tool bus
  → finalize: terminal status, usage, run_finished event
```

**The harness owns** identity, lifecycle (validated transitions), cooperative
cancellation (propagates to tools and child runs), the event stream, approvals
(`waiting_user`; the wall clock stops while waiting), model resolution,
capacity and wall-clock budgets.

**Strategies own** prompts, planning and output shape. `LightChatStrategy` is
the included example; write your own by implementing `name` and
`async run(runtime) -> LoopOutcome`. `runtime.run_child(ChildRequest(...))`
delegates to a child run that inherits the parent's trace, cancellation and a
never-looser approval profile and tool policy.

**Adapters**: `OpenAICompatibleAdapter` (any `/chat/completions` endpoint,
needs the `openai` extra) and `ScriptedAdapter` (deterministic, for tests and
demos). Implement `LLMAdapter.complete(messages, model=, tools=)` for others.

```python
harness = Harness(strategies=registry, bus=bus, adapters=lambda ref, spec: adapter,
                  resolver=ProviderResolver("demo/model"))
result = await harness.run(RunSpec(identity=RunIdentity.new(surface="bot_chat"), prompt="hi"))
```
