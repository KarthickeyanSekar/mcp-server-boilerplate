# Security Policy

## Reporting a vulnerability
Please **don't open a public issue**. Use GitHub's private reporting: **Security → Report a vulnerability** on this repository. Include the version (`/healthz` shows it), steps to reproduce, and the impact you expect.

You'll get an acknowledgement within 3 working days and a fix or mitigation plan within 14 days for confirmed issues.

## Supported versions
Only the latest minor release gets security fixes before 1.0.0.

## Scope and known limits
This server is designed for **internal networks only and has no authentication yet** ([decision 0001](docs/decisions/0001-exposure-and-auth.md)). Anyone who can reach it can call every enabled tool. Read the [threat model](docs/threat-model.md) before deploying, especially:
- **T10** supply chain: install only from the hashed lock files
- **T13** the Redis tools expose the configured Redis to the whole network; they are off by default
- **T14** prompt injection through data returned by tools

Reports showing that these documented limits exist are not vulnerabilities; reports showing a control doesn't work as documented are.
