"""Local quota admission for logical indexing attempts, not provider billing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LocalQuotaReservation:
    provider: str
    kind: str
    units: int
    limit: int

    def __post_init__(self) -> None:
        if (self.provider, self.kind) not in {("gsc", "inspect"), ("indexnow", "submit")}:
            raise ValueError("unsupported local quota")
        if type(self.units) is not int or self.units <= 0:
            raise ValueError("quota units must be a positive integer")
        if type(self.limit) is not int or self.limit < 0:
            raise ValueError("quota limit must be a nonnegative integer")
