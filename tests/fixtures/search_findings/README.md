The JSON preserves the Grep tool input and resulting stream-json tool_result
block from Claude Code 2.1.332 on 2026-12-21. The sample checkout contained
`src/example.txt` with the lines `alpha`, `needle one`, and `needle two`.
A scripted localhost Messages endpoint requested the Grep calls. Claude Code
executed its own Grep tool and emitted every result block. The missing-path
diagnostic's temporary checkout path was replaced with `/checkout`.

The shell replay runs GNU grep against the same sample text in a temporary
directory, using its real process exit status and stdout.
