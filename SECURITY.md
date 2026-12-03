# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | ✅        |

## Reporting a Vulnerability

Email security concerns to the maintainers via GitHub Issues with the `security` label.

## Dependency Security

The core package depends only on `pydantic`, `pyyaml` and `click`. litellm is installed by `provider-litellm-kit`, whose manifest declares `litellm>=1.93,<2`, a floor above the releases 1.82.7 and 1.82.8 that were compromised in a supply chain attack ([BerriAI/litellm#24512](https://github.com/BerriAI/litellm/issues/24512)). Kits are fetched from the `main` branch of [botanarede/beddel](https://github.com/botanarede/beddel) without a pinned version, so review a kit before installing it.
