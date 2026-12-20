"""Service checks of ``bomagent-ops check`` for the all-in-one image (entry point
``bomagent.ops_checks``): the same settings class and start-up rules the app runs."""

from __future__ import annotations

from pydantic import ValidationError

from bomagent_allinone.app import Settings
from bomagent_api.app import check_auth_config, egress_problems
from bomagent_cli.ops import CheckResult
from bomagent_llm.catalog import load_catalog

_DEPENDENT = ("auth-config", "egress-policy")


def _settings_error(exc: ValidationError) -> str:
    reasons = []
    for err in exc.errors(include_input=False, include_url=False):
        where = ".".join(str(part) for part in err["loc"])
        reasons.append(f"{where}: {err['msg']}" if where else str(err["msg"]))
    return "; ".join(reasons) or "invalid settings"


def ops_checks() -> list[CheckResult]:
    """settings (incl. ``*_FILE`` secrets and the validators), sign-in config, egress policy."""
    try:
        settings = Settings()
    except ValidationError as exc:
        results = [CheckResult("FAIL", "settings", _settings_error(exc))]
    except Exception as exc:
        results = [CheckResult("FAIL", "settings", f"cannot load ({type(exc).__name__})")]
    else:
        results = [CheckResult("OK", "settings", f"loaded (environment {settings.environment})")]
        try:
            check_auth_config(settings)
            results.append(CheckResult("OK", "auth-config", f"auth mode {settings.auth_mode}"))
        except RuntimeError as exc:
            results.append(CheckResult("FAIL", "auth-config", str(exc)))
        problems = egress_problems(settings, load_catalog())
        if problems:
            results.append(CheckResult("FAIL", "egress-policy", "; ".join(problems)))
        else:
            results.append(CheckResult("OK", "egress-policy", f"policy {settings.egress_policy}"))
        return results
    return [*results, *(CheckResult("SKIP", n, "settings did not load") for n in _DEPENDENT)]
