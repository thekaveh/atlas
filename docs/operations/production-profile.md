# 7.10. Production profile

This page is for operators who run Atlas with `--profile prod`. It states what the profile guarantees, and what you must add before other people can reach the stack.

## 1. Purpose

`prod` is a set of defaults for a long-running single-operator stack. It is not a hardening profile for a public server. Atlas is not exposed to the internet by default, in either profile.

## 2. What prod changes

`bootstrapper/profiles.yml` holds the full definition. Compared with the default profile, `prod` does the following:

| Setting | Value |
|---|---|
| Published ports (`HOST_BIND_IP`) | `127.0.0.1:`, the same as the default profile |
| Prometheus and Grafana | On (`container`) |
| Docker log rotation | `LOG_MAX_SIZE=10m`, `LOG_MAX_FILE=3` |
| Development sources (`localhost` and `managed-localhost*`) | Refused at start |
| Placeholder secrets | Refused at start (§6) |

[SOURCE Configuration](source-configuration.md), section 9, explains how a profile and your own values combine.

## 3. Binds and ingress

| Variable | Ports | Default |
|---|---|---|
| `INGRESS_BIND_IP` | Kong HTTP, Kong HTTPS and Open WebUI | Empty, which uses `HOST_BIND_IP` |
| `HOST_BIND_IP` | Every other published port: the administrative ports | `127.0.0.1:` |
| `ADMIN_BIND_ACK` | None. It accepts a non-loopback `HOST_BIND_IP` | Empty |

To share Atlas, set `INGRESS_BIND_IP` and keep `HOST_BIND_IP` on loopback. A non-loopback `HOST_BIND_IP` stops the start until `.env` holds `ADMIN_BIND_ACK=admin-ports-exposed`.

**Kong serves some routes with no login**, for example `prometheus.localhost` and `comfyui.localhost`. Anyone who reaches the Kong port can request them. Disable those services, or put your own proxy with a login in front of Kong. [Globals §8.1](../../services/globals/README.md#81-share-atlas-on-your-network) has the details, and [Access and Credentials §2](access-and-credentials.md#2-access-table) lists the login of each route.

## 4. TLS

Kong publishes its container port 8443 as `KONG_HTTPS_PORT`, but Atlas configures no certificate for it. Traffic on the Kong HTTP port and on the Open WebUI port is not encrypted.

You own TLS termination. The one path that Atlas documents is the [cloudflared service](../../services/cloudflared/README.md): TLS ends at Cloudflare, and a tunnel carries requests to Kong. For your own reverse proxy, forward to the Kong HTTP port on loopback.

## 5. Sign-up and email

Supabase Auth ships with development settings in `services/supabase/compose.yml`:

| Setting | Value | Effect |
|---|---|---|
| `GOTRUE_DISABLE_SIGNUP` | `"false"` | Anyone who has the anon key and reaches the API can create an account. |
| `GOTRUE_MAILER_AUTOCONFIRM` | `"true"` | A new account is active at once. Nobody checks the email address. |
| `GOTRUE_SMTP_HOST`, `GOTRUE_SMTP_PORT` | `localhost`, `1025` | No mail server runs at that address, so invitations and password resets do not arrive. |

These values are fixed in the fragment; `.env` cannot change them. Before you share the stack, turn sign-up off, or turn confirmation on and configure a real SMTP server. A parent project can do this in a [compose overlay](reusing-atlas.md) and leave the Atlas files unchanged:

```yaml
services:
  supabase-auth:
    environment:
      GOTRUE_DISABLE_SIGNUP: "true"
```

Open WebUI keeps its own accounts and does not use Supabase Auth.

## 6. Secrets

The first start generates the managed secrets and writes them to `.env`. Under `prod`, a start stops while a managed secret still has the placeholder value from `.env.example`. The check covers only secrets that ship with a placeholder.

Protect `.env`: it holds every credential in clear text. [Access and Credentials](access-and-credentials.md) tells you which value opens which service.

## 7. Administrative access

- Each dashboard keeps its own login. The Kong dashboard login protects only the `*.localhost` route, never the direct port.
- TrueForge has no login on its direct port. Anyone who reaches that port is its administrator.
- Reach the administrative ports from another machine through an SSH tunnel, for example `ssh -L 63079:127.0.0.1:63079 <host>`. The ports then stay on loopback.

## 8. Not supported

- **Isolation between tenants.** Atlas gives no multi-tenant isolation. The services share one database server, one Redis and a common Docker network. Give each team that must not see the data of another team its own stack.
- **Public exposure without your own controls.** Kong rate-limits only SearXNG. Atlas adds no web application firewall and no intrusion detection.
- **High availability.** The stack runs on one Docker host.
