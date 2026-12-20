# ADR-0023: Identity on-prem - the customer's OIDC provider, optional bundled Keycloak

Status: Proposed · 2026-12-09 (night audit `docs/audit/onprem/`; pending acceptance)

## Context
ADR-0005 chose Cognito with SAML/OIDC federation and deliberately made the application depend only on OIDC so that
the provider can be replaced. The Supabase pilot uses Supabase Auth. Neither exists inside a customer's network.
Manufacturers already run an identity provider (Entra ID, AD FS on top of Active Directory, Keycloak) and expect
single sign-on, MFA enforced centrally and deprovisioning when an employee leaves.

## Decision
- The API trusts **one customer OIDC issuer per install** (`BOMAGENT_OIDC_ISSUER`, `BOMAGENT_OIDC_JWKS_URL`,
  audience), with JWKS cached and refreshed; the issuer must be reachable from the install only, never from the
  internet. Organisation-level SSO configuration stays available for multi-tenant installs.
- **LDAP/Active Directory is reached through the IdP**; the product never binds to LDAP itself.
- For customers without an OIDC provider, an **optional Keycloak compose profile** is shipped (AD/LDAP federation,
  TOTP/WebAuthn, SAML brokering), configured by an import file; it is not required.
- **MFA** is enforced at the IdP; the API keeps its step-up check on `amr`/`acr` claims, enabled by default for
  admin roles on-prem.
- **Roles** come from an IdP group claim mapped to `owner/admin/engineer/reviewer/viewer` by configuration, so
  joiners and leavers are managed in the customer's directory.
- **Break-glass:** one local administrator created and rotated by a host CLI command (audited), usable only when the
  IdP is down and only from the host network.
- **SCIM 2.0** provisioning is a later step (separate ADR at the first customer that requires it).

## Consequences
No identity data leaves the customer. The SPA must support a generic OIDC authorization-code + PKCE flow against
the customer's issuer (today it has Supabase and Cognito paths). Session tokens must not live in `sessionStorage`
(audit SEC-02); a backend-for-frontend session with an HttpOnly cookie is the target.

## Alternatives considered
Mandatory bundled Keycloak (one more critical service for every customer to patch); LDAP bind in the API (password
handling in our code, no MFA); local accounts only (fails every enterprise security review).
