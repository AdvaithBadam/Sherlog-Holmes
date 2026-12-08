import os

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, model_validator


class Settings(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, hide_input_in_errors=True)

    @classmethod
    def from_env(cls):
        return cls.model_validate({
            key: os.environ[key.upper()]
            for key in cls.model_fields if key.upper() in os.environ
        })


class Database(Settings):
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = Field(default="sherlog_demo", min_length=1)
    postgres_db: str = Field(default="sherlog_demo", min_length=1)
    postgres_password: SecretStr
    pool_min_size: int = Field(default=5, ge=1, le=100)
    pool_max_size: int = Field(default=5, ge=1, le=100)
    pool_acquire_timeout: float = Field(default=2, gt=0, le=30)

    @model_validator(mode="after")
    def validate_sizes(self):
        if self.pool_min_size > self.pool_max_size:
            raise ValueError("POOL_MIN_SIZE must be <= POOL_MAX_SIZE")
        return self


class Gateway(Settings):
    auth_url: HttpUrl = HttpUrl("http://127.0.0.1:8002")
    user_url: HttpUrl = HttpUrl("http://127.0.0.1:8003")
    order_url: HttpUrl = HttpUrl("http://127.0.0.1:8004")
    pool_acquire_timeout: float = Field(default=2, gt=0, le=30)
    downstream_timeout: float = Field(default=5, gt=0, le=120)

    @model_validator(mode="after")
    def validate_timeout(self):
        if self.downstream_timeout <= self.pool_acquire_timeout:
            raise ValueError("DOWNSTREAM_TIMEOUT must exceed POOL_ACQUIRE_TIMEOUT")
        return self
