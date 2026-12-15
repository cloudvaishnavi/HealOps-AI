from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, IPvAnyAddress, SecretStr, StringConstraints, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Username = Annotated[
    str, StringConstraints(min_length=3, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]+$")
]
DatabaseName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,47}$")]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="HEALOPS_",
        env_ignore_empty=True, extra="ignore", hide_input_in_errors=True,
    )

    mongodb_uri: SecretStr | None = None
    mongodb_dns_server: IPvAnyAddress | None = None
    mongodb_database: DatabaseName = "healops"
    hospital_database: DatabaseName = "healops_hospital"
    inventory_database: DatabaseName = "healops_inventory"
    mongodb_timeout_ms: int = Field(default=3000, ge=250, le=15_000)
    jwt_secret: SecretStr | None = None
    jwt_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    bootstrap_username: Username | None = None
    bootstrap_password: SecretStr | None = None
    enrollment_ttl_seconds: int = Field(default=300, ge=30, le=600)
    heartbeat_timeout_seconds: int = Field(default=90, ge=10, le=600)
    telemetry_retention_days: int = Field(default=30, ge=1, le=365)
    intelligence_url: str | None = None
    intelligence_api_key: SecretStr | None = None
    intelligence_timeout_seconds: float = Field(default=8, ge=1, le=20)
    diagnosis_enabled: bool = False
    diagnosis_interval_seconds: float = Field(default=5, ge=2, le=60)
    cors_origins: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_config(self) -> "Settings":
        if len({self.mongodb_database, self.hospital_database, self.inventory_database}) != 3:
            raise ValueError("HealOps, Hospital, and Inventory database names must be distinct")
        if (self.bootstrap_username is None) != (self.bootstrap_password is None):
            raise ValueError("Set both bootstrap administrator settings together")
        if self.bootstrap_password and not 12 <= len(self.bootstrap_password.get_secret_value()) <= 128:
            raise ValueError("The bootstrap password must contain 12 to 128 characters")
        if self.jwt_secret and len(self.jwt_secret.get_secret_value().encode()) < 32:
            raise ValueError("The JWT secret must contain at least 32 bytes")
        if (self.intelligence_url is None) != (self.intelligence_api_key is None):
            raise ValueError("Configure the intelligence origin and API key together")
        if self.intelligence_url:
            endpoint = urlsplit(self.intelligence_url)
            if (
                endpoint.scheme not in {"http", "https"} or endpoint.hostname not in {"127.0.0.1", "::1"}
                or endpoint.port == 0 or endpoint.username is not None or endpoint.password is not None
                or endpoint.path not in {"", "/"} or endpoint.query or endpoint.fragment
                or any(character.isspace() or character == "\\" for character in self.intelligence_url)
            ):
                raise ValueError("The intelligence service must use a loopback origin")
        if self.intelligence_api_key and (
            len(self.intelligence_api_key.get_secret_value()) < 32
            or not self.intelligence_api_key.get_secret_value().isascii()
            or any(character.isspace() or not character.isprintable()
                   for character in self.intelligence_api_key.get_secret_value())
        ):
            raise ValueError("The intelligence API key must contain at least 32 printable non-space ASCII characters")
        return self
