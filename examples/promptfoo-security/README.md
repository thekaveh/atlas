# Optional local authorization evaluation

Follow [Development §6](../../docs/development.md#6-optional-local-authorization-evaluation) for the supported macOS ARM64 setup, automatic containment qualification, four-case walkthrough and result interpretation.

This optional recipe uses synthetic identities and local files. It changes no default Atlas dependency, service or image. Generated environments, profiles and reports belong in a private workspace outside this directory.

## 1. npm lock and advisories

The lock takes Promptfoo 0.127.0. Within declared ranges it also takes engine.io-client 6.6.9, socket.io-adapter 2.5.9 and cross-spawn 7.1.2. One npm override, `"@opencode-ai/sdk": {"cross-spawn": "^7.1.1"}`, replaces the exact cross-spawn 7.0.6 pin that `@opencode-ai/sdk` declares. On 2026-12-26, `npm audit --package-lock-only` reported zero advisories (#2339). The 2026-11-15 acceptance (#1894) covered nine findings under 0.124.1; none remain.

The macOS qualification has not run on 0.127.0, so this lock is not live-verified until it passes (#2029). The example is not in any shipped image. Its lock is outside the runtime-lock audit, and no CI job runs npm audit on it.
