"""Settings source reading values from files (Docker/Podman secrets, ``/run/secrets/...``).

For a setting ``x`` the variable ``BOMAGENT_X_FILE`` names a file whose content (one trailing
newline removed) becomes the value. Error messages name the variable and the path, never the
content.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, get_args

from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

from bomagent_common.logging import register_secret


def _accepts_text(field: FieldInfo) -> bool:
    annotation = field.annotation
    return annotation is str or str in get_args(annotation)


class SecretFileSettingsSource(PydanticBaseSettingsSource):
    """``BOMAGENT_<FIELD>_FILE`` -> the content of that file, for every text field."""

    def __init__(self, settings_cls: type[BaseSettings]) -> None:
        super().__init__(settings_cls)
        self._prefix = str(settings_cls.model_config.get("env_prefix") or "").upper()

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        # Unused: __call__ reads the environment directly (no per-field alias handling needed).
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for name, field in self.settings_cls.model_fields.items():
            var = f"{self._prefix}{name.upper()}"
            path = os.environ.get(f"{var}_FILE")
            if path is None:
                continue
            if var in os.environ:
                raise ValueError(f"set either {var} or {var}_FILE, not both")
            if not _accepts_text(field):
                raise ValueError(f"{var}_FILE is not supported: {var} is not a text setting")
            try:
                content = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise ValueError(f"cannot read {var}_FILE ({path}): {type(exc).__name__}") from None
            value = content.removesuffix("\n")
            register_secret(value)  # never printed by log lines or tracebacks
            values[name] = value
        return values
