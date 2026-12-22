# Architecture Decision Records

Format: Context → Decision → Consequences → Alternatives considered. The status and date of each ADR are in its file; the table copies them. A new decision = a new file with the next number; changing a decision = a new ADR that supersedes the old one.

| No. | Decision | Status |
|---|---|---|
| [0001](0001-monorepo-modular-services.md) | Monorepo and modular services instead of a monolith or fine-grained microservices | Accepted · 2026-11-09 |
| [0002](0002-aws-eu-only.md) | AWS, EU regions only, multiple accounts | Accepted · 2026-11-09 |
| [0003](0003-compute-ecs-fargate.md) | ECS Fargate + SQS; Lambda only for glue; no Kubernetes | Accepted · 2026-11-09 |
| [0004](0004-multi-tenancy-pooled-rls.md) | Multi-tenancy: pooled model with Postgres RLS, silo for the Enterprise plan | Accepted · 2026-11-09 |
| [0005](0005-identity-oidc-cognito.md) | Identity: OIDC, Amazon Cognito, SSO per organization | Accepted · 2026-11-09 |
| [0006](0006-llm-gateway-eu-providers.md) | LLM Gateway (LiteLLM) and providers with processing in the EU | Accepted · 2026-11-09 |
| [0007](0007-agent-runtime-langgraph.md) | Agent runtime: LangGraph + Claude Agent SDK adapter | Accepted · 2026-11-09 |
| [0008](0008-knowledge-base-pgvector-scopes.md) | Knowledge base: pgvector, global scope + per-tenant spaces | Accepted · 2026-11-09 |
| [0009](0009-ingestion-parser-plugins.md) | Ingestion: parser plugins in an isolated worker | Accepted · 2026-11-09 |
| [0010](0010-observability-otel.md) | Observability: OpenTelemetry + Langfuse | Accepted · 2026-11-09 |
| [0011](0011-audit-append-only.md) | Audit: append-only log with a hash chain and Object Lock | Accepted · 2026-11-09 |
| [0012](0012-cicd-testing.md) | CI/CD in GitHub Actions and the testing strategy | Accepted · 2026-11-09 |
| [0013](0013-iac-cdk-typescript.md) | IaC: AWS CDK in TypeScript + cdk-nag | Accepted · 2026-11-09 |
| [0014](0014-frontend-react-shadcn.md) | Frontend: React + Vite + shadcn/ui | Accepted · 2026-11-09 |
| [0015](0015-api-rest-openapi.md) | API: REST + OpenAPI 3.1 + SSE | Accepted · 2026-11-09 |
| [0016](0016-db-migrations-package.md) | One migration package with hand-written DDL and database roles | Accepted · 2026-11-09 (pending acceptance) |
| [0017](0017-supabase-pilot-variant.md) | Second, lightweight deployment variant on Supabase (EU) for pilots | Proposed · 2026-11-12 (pending acceptance) |
| [0018](0018-deployment-tiers.md) | Deployment tiers: Standard (Fly + Supabase) and Enterprise (AWS) | Proposed · 2026-11-16 (pending acceptance) |
| [0019](0019-visual-direction-fabrication-drawing.md) | Visual direction: fabrication drawing (sheet with zones, title block, board panel) | Accepted · 2026-11-24 |
| [0020](0020-bmp-brand-on-fabrication-drawing.md) | BMP brand (colours, Instrument Sans, 6 px radius, logo) on the fabrication-drawing structure | Accepted · 2026-12-08 |
| [0021](0021-design-revisions.md) | Design revisions: a run is pinned to a frozen set of design files | Accepted · 2026-12-08 |
