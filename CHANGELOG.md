# Changelog

## Unreleased

### Changed

- Exceptions raised by `wrap` now pass through that folder's `recover` hooks and its ancestors' hooks. Matched-route 403 and 406 responses also pass through `recover`, and unmatched dev 404s use the root boundary's recovery and layouts.

### Removed

- Removed `represent()` from the `1.0.0a3` alpha API. Use `@Representation(media_type, view)` directly and stack decorators to offer multiple formats.

### Fixed

- OpenAPI now documents fixed-status recover replacements when matching branches of a recover union cover the declared failure, including when several branches together cover its payload union. Non-documentable catch-all hooks still take precedence over later hooks.
- Recover matching now unwraps `NewType` annotations. OpenAPI also recognizes `Literal` and `None` failure payloads when their values satisfy the runtime recover check.
- Request binding and view and layout parameter inspection now use the underlying type of `NewType` annotations. For example, a `NewType` over `list[str]` binds repeated query values as a list, matching the OpenAPI array schema.
