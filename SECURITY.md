# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 1.x     | ✅ Yes     |
| < 1.0   | ❌ No      |

## Reporting a Vulnerability

**Do not** open a public GitHub issue for a security vulnerability.

Report security issues **privately**. Use one of these methods:

- [GitHub Security Advisories](https://github.com/tinkerologie/wattpilot-api/security/advisories/new)
- An email directly to the maintainer. The address is on the [GitHub profile](https://github.com/ruaan-deysel).

Give as much detail as possible:

- Description of the vulnerability
- Steps to reproduce
- Potential impact
- Suggested fix (if any)

You will get an acknowledgement within **48 hours**. For a confirmed vulnerability, you will get a patch within **14 days**.

## Security Measures

This library implements a reverse-engineered WebSocket API for Fronius Wattpilot EV chargers. The library and the project use these security controls:

### Authentication (OWASP A07)

- **PBKDF2-SHA512** with 100 000 iterations for standard devices.
- **bcrypt** (cost factor 8) with SHA-256 pre-hashing for Wattpilot Flex devices. This is the same as the bcrypt.js implementation in the firmware.
- The library uses `secrets.token_hex()` (a cryptographically secure RNG) to make authentication tokens.

### Cryptographic Integrity (OWASP A02)

- The library puts each `setValue` message in a `securedMsg` envelope. An **HMAC-SHA256** signature of the JSON payload signs the envelope.
- The library never sends passwords in plaintext. The authentication handshakes use only the derived hash.
- Cloud connections use `wss://` (TLS). Local LAN connections use `ws://`, which is standard for device APIs on a home network.

### Dependency Management (OWASP A06)

- **Dependabot** is enabled for `pip` (Python) dependencies and `github-actions` dependencies. It makes updates weekly.
- **Bandit** SAST runs on `src/` as a pre-commit hook.
- The maintainers run **pip-audit** and **Bandit** before each release.

### CI/CD Pipeline (OWASP A05, A08)

- GitHub Actions workflows use **least-privilege permissions**. The default is `contents: read`.
- PyPI publishing uses **OIDC Trusted Publishing**. The project does not keep long-lived API tokens as secrets.
- All third-party actions are pinned to a full commit SHA. Dependabot keeps them up to date.

### Input Handling (OWASP A03)

- If an MQTT topic value has format-string characters, the library sanitises the value before template substitution.
- The library validates property names from MQTT against the YAML API definition before it processes them.
- The library safely ignores unknown properties from newer firmware. These properties do not cause `KeyError` crashes.

## Vulnerability Disclosure History

There are no disclosed vulnerabilities at this time.
