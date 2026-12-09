# Local development stack

`compose.yaml` here is the stack behind `just up` / `just down` / `just demo`: PostgreSQL, a mock AWS (moto: S3, SQS),
the per-service Python images, LiteLLM, and the Grafana LGTM observability image. It runs with
`BOMAGENT_ENVIRONMENT=local` and local-development default credentials.

**It is for developers only. Do not give it to customers and do not run it in production.**

Customer installations use the on-prem bundle in [`deploy/onprem/`](../onprem/README.md) (one Linux host, the
all-in-one image, TLS proxy, no cloud account). Its runbooks are in
[`docs/platform/runbooks/onprem/`](../../docs/platform/runbooks/onprem/README.md).

Subdirectories: `aws-init/` (creates the buckets and queues in moto), `litellm/` (gateway config for local
development), `postgres/` (role bootstrap script).
