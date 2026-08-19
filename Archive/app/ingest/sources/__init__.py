"""Source registry — maps config slugs to adapter instances."""
from __future__ import annotations

from .arbeitnow import ArbeitnowSource
from .base import Source
from .remotive import RemotiveSource
from .weworkremotely import WeWorkRemotelySource

_REGISTRY = {
    RemotiveSource.name: RemotiveSource,
    ArbeitnowSource.name: ArbeitnowSource,
    WeWorkRemotelySource.name: WeWorkRemotelySource,
}


def build_sources(names: tuple[str, ...]) -> list[Source]:
    """Instantiate enabled sources in the given priority order, skipping unknown."""
    out: list[Source] = []
    for name in names:
        cls = _REGISTRY.get(name)
        if cls:
            out.append(cls())
    return out


__all__ = ["Source", "build_sources"]
