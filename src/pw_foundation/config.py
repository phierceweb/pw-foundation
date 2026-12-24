"""
Centralized configuration loader.

Resolution order (highest priority wins):
    1. Explicit overrides passed to AppConfig()
    2. Environment variables (loaded from .env via python-dotenv)
    3. YAML config file (project-level domain config)
    4. Defaults

Usage in a project::

    from pw_foundation.config import AppConfig

    class MyConfig(AppConfig):
        # Declare project-specific settings with defaults
        SITE_NAME: str = "My App"
        CACHE_TTL_SECONDS: int = 300

    cfg = MyConfig(
        env_file=Path(".env"),
        yaml_file=Path("myapp.yaml"),
    )

    # Access settings as attributes
    cfg.APP_NAME            # from env or default
    cfg.SITE_NAME           # from env, yaml, or default
    cfg.yaml                # raw dict from yaml file
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from pw_foundation.exceptions import ConfigurationError


def _to_bool(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes", "on")


def _to_list(val: str, sep: str = ",") -> list[str]:
    return [s.strip() for s in val.split(sep) if s.strip()]


def _unreadable_as(val: str, default: Any) -> str | None:
    """``"int"`` or ``"float"`` when the default is that number and ``val`` cannot be read as one."""
    if isinstance(default, bool) or not isinstance(default, (int, float)):
        return None
    number: type[int] | type[float] = int if isinstance(default, int) else float
    try:
        number(val)
    except ValueError:
        return number.__name__
    return None


class AppConfig:
    """Base configuration class. Subclass in each project to add domain settings.

    Built-in settings (all overridable via env vars): LOG_LEVEL, LOG_FILE,
    APP_NAME, APP_URL. The framework settings
    (database, LLM providers, web server, rate limits) live on pw-core's
    ``pw_core.config.AppConfig`` subclass; a project on pw-core subclasses that.
    """

    # --- Built-in defaults (env var name = attribute name) ---
    LOG_LEVEL: str = "INFO"
    LOG_FILE: str = ""
    APP_NAME: str = "App"
    APP_URL: str = ""

    # Populated by yaml_file loading
    yaml: dict[str, Any]

    def __init__(
        self,
        *,
        env_file: Path | str | None = None,
        yaml_file: Path | str | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        # 1. Load .env
        if env_file:
            load_dotenv(Path(env_file))

        # 2. Load YAML (missing file is non-fatal; malformed file is a deploy error)
        self.yaml = {}
        if yaml_file:
            yp = Path(yaml_file)
            if yp.exists():
                import yaml

                from pw_foundation.utils.yaml import safe_load

                try:
                    with open(yp, encoding="utf-8") as f:
                        self.yaml = safe_load(f) or {}
                except yaml.YAMLError as e:
                    raise ConfigurationError(f"Malformed YAML config file: {yp}: {e}") from e
                except Exception:
                    import warnings

                    warnings.warn(f"Failed to load {yp}", stacklevel=2)

        # 3. Resolve each declared setting
        self._resolve_all()

        # 4. Apply explicit overrides last
        if overrides:
            for k, v in overrides.items():
                setattr(self, k, v)

    def _resolve_all(self) -> None:
        """Walk class hierarchy, resolve each declared setting.

        Iterates base → subclass so that subclass defaults override parent
        defaults. Per-key priority: env var > top-level YAML key (exact
        upper-case attr name; lower-case domain keys stay inert) > class
        default. Mutable values are copied so instances never share state.
        A number the environment gives that cannot be read is warned about.
        """
        yaml_map = self.yaml if isinstance(self.yaml, dict) else {}
        # By key, so a setting declared again warns once, with the default in use.
        from_env: dict[str, tuple[str, Any]] = {}
        for cls in reversed(type(self).__mro__):
            for key, default in vars(cls).items():
                if key.startswith("_") or callable(default) or hasattr(default, "__get__"):
                    continue
                if key == "yaml":
                    continue
                env_val = os.environ.get(key)
                if env_val is not None:
                    setattr(self, key, self._coerce(key, env_val, default))
                    from_env[key] = (env_val, default)
                elif key.isupper() and key in yaml_map:
                    setattr(self, key, self._coerce_yaml(key, yaml_map[key], default))
                else:
                    setattr(self, key, copy.deepcopy(default))

        for key, (env_val, default) in from_env.items():
            expected = _unreadable_as(env_val, default)
            if expected is not None:
                from pw_foundation.log import get_logger  # loads structlog, so only when needed

                get_logger(__name__).warning(
                    "env_var_malformed",
                    var=key,
                    value=env_val,
                    expected=expected,
                    falling_back_to=default,
                )

    def _coerce(self, key: str, env_val: str, default: Any) -> Any:
        """Coerce an env string to the type implied by the default value."""
        if isinstance(default, bool):
            return _to_bool(env_val)
        if isinstance(default, int):
            try:
                return int(env_val)
            except ValueError:
                return default
        if isinstance(default, float):
            try:
                return float(env_val)
            except ValueError:
                return default
        if isinstance(default, list):
            return _to_list(env_val)
        return env_val.strip()

    def _coerce_yaml(self, key: str, val: Any, default: Any) -> Any:
        """YAML strings take the env coercion path; other values arrive typed."""
        if isinstance(val, str):
            return self._coerce(key, val, default)
        if isinstance(default, bool):
            return bool(val)
        if isinstance(default, float) and isinstance(val, int) and not isinstance(val, bool):
            return float(val)
        return copy.deepcopy(val)

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-style access for optional lookups."""
        return getattr(self, key, default)


__all__ = ["AppConfig"]
