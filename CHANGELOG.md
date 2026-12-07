# Changelog

## Unreleased

### Fixed

- OpenAPI now documents fixed-status recover replacements when matching branches of a recover union cover the declared failure, including when several branches together cover its payload union. Non-documentable catch-all hooks still take precedence over later hooks.
- Recover matching now unwraps `NewType` annotations. OpenAPI also recognizes `Literal` and `None` failure payloads when their values satisfy the runtime recover check.
- Request binding and view and layout parameter inspection now use the underlying type of `NewType` annotations. For example, a `NewType` over `list[str]` binds repeated query values as a list, matching the OpenAPI array schema.
