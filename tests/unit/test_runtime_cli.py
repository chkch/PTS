"""Runtime commands must report failures, not expose secrets or silently migrate on serve."""

import json
import os

import pytest
from pts_platform import cli, runtime
from test_runtime_config import env


def install_environment(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("PTS_"):
            monkeypatch.delenv(name)
    for name, value in env().items():
        monkeypatch.setenv(name, value)


def test_configuration_error_is_fixed_json_and_nonzero(monkeypatch, capsys):
    install_environment(monkeypatch)
    monkeypatch.setenv("PTS_POSTGRES_DSN", "invalid-private-password")
    assert cli.main(["migrate"]) == 2
    output = capsys.readouterr().out
    assert json.loads(output)["code"] == "CONFIGURATION_INVALID"
    assert "private-password" not in output


@pytest.mark.parametrize("failed_stage", ["postgres", "clickhouse"])
def test_migration_failure_is_nonzero_and_does_not_claim_cross_database_atomicity(
    monkeypatch, capsys, failed_stage
):
    install_environment(monkeypatch)
    calls = []

    def pg(*args):
        calls.append("postgres")
        if failed_stage == "postgres":
            raise RuntimeError("private-password")

    def ch(settings):
        calls.append("clickhouse")
        raise RuntimeError("private-password")

    monkeypatch.setattr(cli.command, "upgrade", pg)
    monkeypatch.setattr(cli, "clickhouse_client", ch)
    assert cli.main(["migrate"]) == 1
    assert calls == (["postgres"] if failed_stage == "postgres" else ["postgres", "clickhouse"])
    output = capsys.readouterr().out
    assert "private-password" not in output
    assert json.loads(output)["code"] == failed_stage.upper() + "_MIGRATION_FAILED"


def test_serve_uses_configured_app_and_does_not_apply_migrations(monkeypatch):
    from types import SimpleNamespace

    install_environment(monkeypatch)
    settings = runtime.RuntimeSettings.from_environment(env())
    app = SimpleNamespace(state=SimpleNamespace(runtime_settings=settings))
    monkeypatch.setattr(cli, "app_from_environment", lambda: app)
    calls = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(cli.command, "upgrade", lambda *args: pytest.fail("Unexpected migration"))
    assert cli.main(["serve"]) == 0
    assert calls[0][0] == (app,)
    assert calls[0][1]["host"] == settings.host and calls[0][1]["port"] == settings.port
    assert calls[0][1]["lifespan"] == "on"


@pytest.mark.parametrize("healthy", [True, False])
def test_check_exit_code_tracks_actual_dependencies(monkeypatch, capsys, healthy):
    from types import SimpleNamespace

    install_environment(monkeypatch)
    app = SimpleNamespace(
        state=SimpleNamespace(runtime_settings=runtime.RuntimeSettings.from_environment(env()))
    )
    monkeypatch.setattr(cli, "app_from_environment", lambda: app)
    monkeypatch.setattr(
        cli,
        "check_dependencies",
        lambda settings: {"postgres": "ok", "clickhouse": "ok" if healthy else "unavailable"},
    )
    assert cli.main(["check"]) == (0 if healthy else 1)
    assert json.loads(capsys.readouterr().out)["status"] == ("ready" if healthy else "not_ready")
