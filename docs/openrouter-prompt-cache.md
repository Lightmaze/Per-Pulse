# Opt in to OpenRouter Claude prompt caching

For an explicitly selected Claude model on OpenRouter, you can request
[automatic prompt caching](https://openrouter.ai/docs/api/api-reference/chat/send-chat-completion-request).
Use the normal Per Pulse model configuration and add:

```sh
export P_PULSE_CHAT_ENDPOINT='https://openrouter.ai/api/v1/chat/completions'
export P_PULSE_CHAT_MODEL='anthropic/claude-sonnet-4.6'
export P_PULSE_PROVIDER_NAMESPACE='openrouter'
export P_PULSE_OPENROUTER_PROMPT_CACHE='1'
per-pulse doctor
per-pulse
```

Keep your existing server-side API key. In PowerShell, use `$env:NAME = 'value'`
for the same environment variables. To stop requesting explicit caching, set
`P_PULSE_OPENROUTER_PROMPT_CACHE=0` (or unset it) and restart Per Pulse. The
setting is read at startup; the default is unchanged.

OpenRouter places an ephemeral cache breakpoint; Per Pulse retains the same
session affinity and sends the normal Work transcript. No longer cache TTL is
requested. Cache writes can cost more than ordinary input. Use the page's
reported cache read/write counters and your OpenRouter Activity or billing
records to decide whether it is worthwhile. A stable prefix and routing key
alone do not guarantee cache hits. The local `doctor` does not contact OpenRouter.

This setting accepts an explicit `anthropic/claude-...` model only at OpenRouter's
canonical Chat Completions endpoint. It does not change other providers,
OpenRouter's automatic routing models, or Anthropic's direct compatibility API.

Provider reference: [OpenRouter prompt caching and sticky routing](https://openrouter.ai/blog/tutorials/prompt-caching-sticky-routing/).
