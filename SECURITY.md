# Security Policy

PRomop holds patient health records. We want to hear about every weakness in it.

## Reporting a vulnerability

Email **support@phrame.org**. Do not open a public issue, pull request or discussion
for a vulnerability.

Include:

- what you found and where (file, endpoint, commit)
- steps to reproduce, or a proof of concept
- the impact you believe it has
- whether an AI agent or automated tool found it, and whether you confirmed it yourself

Never put real patient data in a report. Reproduce with synthetic data. See
[Synthetic patient generation](docs/SYNTHETIC_PATIENT_GENERATION.md).

## What to expect

- We acknowledge a report within 3 business days.
- We send an assessment within 10 business days: confirmed, not reproduced, or out of scope.
- We tell you when a fix is released, and we credit you if you want credit.
- Please give us 90 days, or until a fix is released if that is sooner, before you publish.

## Testing PRomop

You are welcome to test PRomop, by hand or with AI agents. The source is public so that
you can.

**In scope**

- the source code in this repository
- an instance of PRomop that you operate yourself

An instance you operate is yours to test. We recommend a copy loaded with synthetic data.

**Out of scope. Do not test these.**

- any instance operated by PHRAME, including `promop.onrender.com`
- any instance operated by another organisation
- any system holding real patient data that you do not operate
- denial of service, social engineering and physical attacks
- third-party services that PRomop connects to

Testing someone else's instance is an attack on their patients. It is not research under
this policy, and we cannot authorise it.

## Good faith

If you stay within this policy, we treat your research as authorised with respect to our
code. We will work with you and will not pursue legal action against you for it. This
covers PHRAME only. It does not bind the operator of any other instance.

## Supported versions

We fix vulnerabilities on `dev` and ship them in the next release from `main`. Older
releases do not receive fixes. Run the latest release.

## What we claim, and where to check it

Each claim names the place to start. Point an agent at it and ask whether the claim holds.

| Claim | Start here |
| --- | --- |
| Secure defaults that do not depend on `DEBUG` | [docs/security-settings.md](docs/security-settings.md) |
| Audit records are signed and hash-chained, so alteration or removal is detectable | `patient_portal/models.py` (`AuditEvent`), `python manage.py verify_audit_integrity` |
| The limits of that audit claim | [docs/phrs-fm-conformance-claim.md](docs/phrs-fm-conformance-claim.md), section 7 |
| Every build runs a dependency audit, static analysis and a secret scan | `.github/workflows/ci.yml` |
| Security-sensitive changes need approval from a second writer | `.github/scripts/security-review.cjs`, `CODEOWNERS`, [docs/soc2/change-management.md](docs/soc2/change-management.md) |
| Error reporting is off by default and strips request bodies, query strings and secrets | `promop/sentry.py`, [docs/sentry.md](docs/sentry.md) |

If a claim does not hold, that is a vulnerability report. Send it.

## Independent assessment

PRomop has not yet had an independent penetration test. One is planned once the CancerBot
deployment on PRomop is ready. PRomop holds no security certification today.

The findings of an August 2026 security audit, and their remediation status, are in
[docs/promop-security-soc2-remediation-plan.md](docs/promop-security-soc2-remediation-plan.md).

This section will be updated when the penetration test is complete.
