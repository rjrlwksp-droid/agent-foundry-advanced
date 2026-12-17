"""Bind a role to a user-selected adapter, independently of task classification."""

from __future__ import annotations

from dataclasses import dataclass

from .runtime import StopRun


@dataclass(frozen=True)
class Adapter:
    backend: str
    image_tool: str


ADAPTERS = {
    "agy": Adapter("agy", "Nano Banana 3"),
    "codex": Adapter("codex-exec", "GPT Image"),
}
UNBOUND = ("primary", "peer")


def pair(settings: dict, *, required: bool = False) -> tuple[str, str]:
    """Exactly two direct adapters. A missing executable never changes either role."""
    primary = settings.get("primary")
    if primary is None:
        if required:
            raise StopRun("Choose a primary tool with --primary or set primary in a trusted configuration")
        return UNBOUND
    if not isinstance(primary, str) or primary not in ADAPTERS:
        raise StopRun("Choose one supported primary tool: " + ", ".join(ADAPTERS))
    (peer,) = [name for name in ADAPTERS if name != primary]
    return primary, peer


def review_model(
    settings: dict, peer: str, override: str | None = None, *, carbon: bool = False
) -> str | None:
    requested = override or ("carbon" if carbon else settings.get("reviewer"))
    if requested is None:
        return None
    if not isinstance(requested, str) or not requested.strip() or requested.startswith("-"):
        raise StopRun("Specify a valid reviewer model")
    if carbon and "carbon" not in requested.casefold():
        raise StopRun("The requested Carbon review conflicts with --review-model")
    if peer == "codex" and any(s in requested.casefold() for s in ("carbon", "hydrogen", "gemini", "neon")):
        raise StopRun("This reviewer requires the AGY adapter in the peer role")
    return requested
