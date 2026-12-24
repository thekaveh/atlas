# Optional local authorization evaluation

Follow [Development §6](../../docs/development.md#6-optional-local-authorization-evaluation) for the supported macOS ARM64 setup, automatic containment qualification, four-case walkthrough and result interpretation.

This optional recipe uses synthetic identities and local files. It changes no default Atlas dependency, service or image. Generated environments, profiles and reports belong in a private workspace outside this directory.

## 1. Accepted npm advisories

The lock takes Promptfoo 0.126.0 (Dependabot; 0.127.0 is newer and untried here) with the other Dependabot updates of 2026-12 (mongoose, engine.io, fast-xml-parser, node-forge, glob, minimatch, semver, parse5 and hono). npm still reports seven GHSA advisories, on cross-spawn, basic-ftp and ws, which Promptfoo's children pin. Clearing them needs npm overrides that break Promptfoo's declared ranges. Those overrides cannot be verified here until the macOS qualification passes (#2029).

The owner accepted these advisories for this optional example on 2026-11-15 (#1894). The example is not in any shipped image. Its lock is outside the runtime-lock audit, and no CI job runs npm audit on it.
