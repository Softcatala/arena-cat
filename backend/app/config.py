"""Configuració de l'aplicació, llegida de variables d'entorn o del fitxer .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

# El .env viu a l'arrel del repositori (un nivell per sobre de backend/).
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Components de connexió a PostgreSQL. Les URLs es componen a partir d'aquí."""

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")

    db_host: str = "localhost"
    postgres_port: int = 5432
    # Superusuari: migracions i tests.
    postgres_user: str
    postgres_password: str
    postgres_db: str
    # Rol d'aplicació amb permisos limitats: el consumeix el servei.
    app_db_user: str
    app_db_password: str
    # HMAC Secret Key
    hmac_secret_key: str
    # Secret específic per signar/hashar tokens de sessió.
    session_secret: str
    # Token d'accés a les dades administratives; buit desactiva l'accés.
    admin_api_token: SecretStr = SecretStr("")
    # Pepper per derivar email_hash i detectar re-registres.
    email_hash_pepper: str
    # Versió de consentiment acceptada al registre.
    consent_version: str = "v1"
    # Exigeix verificació de correu abans d'iniciar sessió i votar.
    require_email_verification: bool = False
    # Segons que cal esperar abans de reenviar el correu de verificació al mateix compte.
    verification_resend_cooldown_seconds: int = 60
    # Segons que cal esperar abans de tornar a enviar un correu de restabliment de
    # contrasenya al mateix compte.
    password_reset_cooldown_seconds: int = 60
    # Servidor SMTP dels correus transaccionals. Sense `smtp_host` no s'envia res:
    # el missatge es deixa al log, cosa que permet provar el flux en desenvolupament.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    email_from_address: str = "arena@softcatala.org"
    email_from_name: str = "Arena Cat"
    # URL pública del frontend, per construir els enllaços dels correus.
    frontend_base_url: str = "http://localhost:5173"
    # Orígens (separats per comes) des d'on un navegador pot cridar l'API amb credencials, com
    # `https://arena.softcatala.org`. Sense cap, només s'accepten peticions del mateix origen.
    cors_allowed_origins: str = ""
    # Configuració de la cookie i la sessió d'autenticació.
    session_ttl_hours: int
    cookie_name: str
    # Prefix públic de l'API (p. ex. `/arena_cat/v1/api`): el navegador només hi envia la cookie.
    cookie_path: str = "/"
    cookie_secure: bool
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    def _url(self, user: str, password: str, database: str) -> str:
        return URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host=self.db_host,
            port=self.postgres_port,
            database=database,
        ).render_as_string(hide_password=False)

    @property
    def database_admin_url(self) -> str:
        """Superusuari, per a les migracions d'Alembic."""
        return self._url(self.postgres_user, self.postgres_password, self.postgres_db)

    @property
    def database_url(self) -> str:
        """Rol d'aplicació amb permisos limitats, per al servei."""
        return self._url(self.app_db_user, self.app_db_password, self.postgres_db)

    @property
    def database_test_url(self) -> str:
        """Base de dades aïllada per als tests."""
        return self._url(self.postgres_user, self.postgres_password, f"{self.postgres_db}_test")

    @property
    def allowed_origins(self) -> list[str]:
        """Orígens de `cors_allowed_origins`, sense espais ni barra final."""
        origins = (origin.strip().rstrip("/") for origin in self.cors_allowed_origins.split(","))
        return [origin for origin in origins if origin]

    @property
    def cookie_max_age(self) -> int:
        """Durada de la cookie de sessió en segons, derivada del TTL de sessió."""
        return self.session_ttl_hours * 3600


@lru_cache
def get_settings() -> Settings:
    return Settings()
