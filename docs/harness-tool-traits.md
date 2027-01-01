# The owned harness's tool traits

The spec of how the owned harness labels its tools: read-only, destructive, safe to run in parallel. The choice of runtime is settled, but that runtime is not in this repository yet, so this page writes the tool policy down for it to be built against.

**Status: a spec, not enforced anywhere yet.** No ghost's run, no scheduled job and no OpenCode run reads it today: the OpenCode layer (`scripts/agentlib/opencode_cli.py`) is unchanged, and the MCP servers' own annotations (`ghosts_mcp.TOOL_HINTS`, [media.md](media.md)) stay hints for hosts. The traits become enforced only when the owned harness's registry, job policy and dispatcher import the reference checker below; until then nothing here should be read as a guarantee.

Where it lives:

- `scripts/agentlib/harness-tool-traits.json`: the three traits in words, and the worked examples below as data. The engine carries this file into each business's copy. The source checkout also exposes a byte-identical regular file at `data/harness-tool-traits.json`. When editing the spec, update the bundled file first and copy it to the checkout path.
- `scripts/agentlib/tooltraits.py`: the reference checker (`check_registry`, `offered`, `destructive_gate`, `batches`).
- `tests/test_harness_tool_traits.py`: the examples, run against the checker.

## The three traits

Every tool in the harness's registry carries all three, each a JSON boolean:

| Trait | True means |
| --- | --- |
| `read_only` | It changes nothing anywhere: no file, no store, no outside system. |
| `destructive` | It may change or remove what is already there, not only add. |
| `parallel_safe` | Calls of it may run at the same time as other parallel-safe calls without either seeing the other's effects. |

A registry is refused, whole, when any tool:

- has no `traits`, or lacks any of the three (no default: a missing trait is never read as `false`);
- has a trait that is not a boolean (`0`, `1`, `"false"` and `null` are refused);
- has a trait the spec does not know (a typo such as `readonly` is refused, never ignored);
- is both `read_only` and `destructive`;
- has no name, or the same name as another tool.

The refusal names every wrong entry, not only the first. A call to a tool the registry does not hold is refused too.

## Example 1: a read-only job

A job marked read-only (a scout, a reviewer reading a diff) is offered only the tools whose `read_only` is true; the others are not hidden behind a prompt, they are not in its tool list at all. With the example registry, the scout is offered `grep` and `read_file`, never `write_file`, `add_comment` or `shell`. A job that writes is offered every tool.

## Example 2: a destructive call

A job's policy for destructive calls is one of two:

- `confirm`: the call runs only with a person's yes for that call. Without one it is refused.
- `log`: the call runs only once its log line (`destructive call: <tool>`) is written. With no log, or a log write that fails, it is refused: a destructive call never runs unlogged.

A call to a tool that is not destructive runs under either policy without asking. Any other policy name is refused.

## Example 3: parallel dispatch

The dispatcher keeps the calls' order and runs together only consecutive calls of parallel-safe tools; every other call is a batch of its own, so it starts after everything before it finished and before anything after it starts. The calls `read_file, grep, write_file, read_file, read_file, shell` go out as four batches: `[read_file, grep]`, `[write_file]`, `[read_file, read_file]`, `[shell]`.

## Relation to MCP's annotations

`read_only` and `destructive` mean what MCP's `readOnlyHint` and `destructiveHint` mean; MCP has no word for `parallel_safe`. The difference is that here they are required and checked, never hints, and a tool from an MCP server gets its traits from the harness's own registry, never from what the server says about itself.
