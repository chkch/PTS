"""Resolve HTTP configuration into an immutable snapshot; no runtime secrets."""

from .models import (
    SCOPES,
    ApprovedOverride,
    HttpConfig,
    HttpRequestSpec,
    Layer,
    ProfileVersion,
    ResolvedHttpRequest,
    Snapshot,
    Source,
    checksum,
)


class ResolutionError(ValueError):
    """Stable, non-sensitive domain error code."""


def resolve_http(
    request: HttpRequestSpec,
    layers: tuple[Layer, ...] = (),
    profiles: tuple[ProfileVersion, ...] = (),
    approval: ApprovedOverride | None = None,
) -> Snapshot:
    scopes = [layer.scope for layer in layers]
    if len(scopes) != len(set(scopes)):
        raise ResolutionError("DUPLICATE_LAYER")
    registry = {}
    for profile in profiles:
        key = (profile.ref.asset_id, profile.ref.version)
        if key in registry:
            raise ResolutionError("PROFILE_DUPLICATE")
        registry[key] = profile

    values = dict(
        connect_timeout_ms=5000,
        request_timeout_ms=30000,
        tls_verify=True,
        follow_redirects=False,
        retries=0,
    )
    sources = {key: Source(field=key, scope="platform") for key in values}
    headers = {}
    used = {}
    approval_id = None

    def apply(config, scope, profile_ref=None):
        for key in type(config).model_fields:
            if key == "headers":
                for header in config.headers:
                    if header.value is None:
                        headers.pop(header.name, None)
                    else:
                        headers[header.name] = header
                    field = f"header:{header.name}"
                    sources[field] = Source(field=field, scope=scope, profile=profile_ref)
            elif (value := getattr(config, key)) is not None:
                values[key] = value
                sources[key] = Source(field=key, scope=scope, profile=profile_ref)

    for layer in sorted(layers, key=lambda layer: SCOPES.index(layer.scope)):
        if layer.scope == "execution":
            if (
                approval is None
                or approval.project_id != request.project_id
                or approval.override_sha256 != checksum(layer.model_dump(mode="json"))
            ):
                raise ResolutionError("APPROVAL_REQUIRED")
            approval_id = approval.approval_id
        for ref in layer.profiles:
            profile = registry.get((ref.asset_id, ref.version))
            if profile is None:
                raise ResolutionError("PROFILE_NOT_FOUND")
            if profile.project_id != request.project_id:
                raise ResolutionError("PROFILE_PROJECT_MISMATCH")
            if profile.status != "published":
                raise ResolutionError("PROFILE_NOT_PUBLISHED")
            if ref != profile.ref or ref.content_sha256 != checksum(
                profile.config.model_dump(mode="json")
            ):
                raise ResolutionError("PROFILE_DIGEST_MISMATCH")
            apply(profile.config, layer.scope, ref)
            used[(ref.asset_id, ref.version)] = ref
        apply(layer.config, layer.scope)

    if "base_url" not in values:
        raise ResolutionError("BASE_URL_REQUIRED")
    config = HttpConfig(**values, headers=tuple(headers[key] for key in sorted(headers)))
    payload = ResolvedHttpRequest(
        spec=request,
        config=config,
        sources=tuple(sources[key] for key in sorted(sources)),
        profile_versions=tuple(used[key] for key in sorted(used)),
        approval_id=approval_id,
    )
    return Snapshot(payload=payload, digest=checksum(payload.model_dump(mode="json")))
