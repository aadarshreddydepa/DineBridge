from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class StaffPrincipal:
    id: UUID
    email: str
    full_name: str
    session_id: UUID


@dataclass(frozen=True)
class GuestPrincipal:
    access: dict  # the browser_access row

    @property
    def id(self):
        return self.access["id"]


@dataclass(frozen=True)
class Target:
    """The tenant (and outlet, when there is one) a staff request acts on, with the caller's roles there."""
    tenant_id: UUID
    outlet_id: UUID | None
    brand_id: UUID | None
    roles: frozenset
