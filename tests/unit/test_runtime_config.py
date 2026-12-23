"""The installed runtime fails closed on incomplete/conflicting configuration."""

import pytest
from pts_platform.runtime import RuntimeConfigurationError, RuntimeSettings


def env(**changes):
    return {
        "PTS_POSTGRES_DSN": "postgresql://operator:private-password@127.0.0.1:5432/pts",
        "PTS_CLICKHOUSE_DSN": "http://pts:private-password@127.0.0.1:8123/default",
        "PTS_PROJECT_WRITERS_FILE": "writers.json",
    } | changes


def test_secrets_are_hidden_and_control_factory_uses_one_database_without_mutating_env():
    source = env(UNRELATED_SECRET="also-private")
    settings = RuntimeSettings.from_environment(source)
    assert "private-password" not in repr(settings) + settings.model_dump_json()
    target = settings.control_environment(source)
    assert target["PTS_DATASET_POSTGRES_DSN"] == target["PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN"]
    assert "UNRELATED_SECRET" not in target
    assert "PTS_DATASET_POSTGRES_DSN" not in source


@pytest.mark.parametrize(
    "changes",
    [
        {"PTS_POSTGRES_DSN": ""},
        {"PTS_POSTGRES_DSN": "invalid-private-password"},
        {"PTS_CLICKHOUSE_DSN": ""},
        {"PTS_CLICKHOUSE_DSN": "file:///private-password"},
        {"PTS_CLICKHOUSE_DSN": "http://host:99999/default"},
        {"PTS_CLICKHOUSE_DSN": "http://host/default?verify=false"},
        {"PTS_CLICKHOUSE_DSN": "http://host/default#private-password"},
        {"PTS_PROJECT_WRITERS_FILE": ""},
        {"PTS_DATASET_DB": "legacy.sqlite"},
        {"PTS_DATASET_POSTGRES_DSN": "postgresql://other/private-password"},
        {"PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN": "postgresql://other/private-password"},
        {"PTS_DEPENDENCY_TIMEOUT_SECONDS": "0"},
        {"PTS_DEPENDENCY_TIMEOUT_SECONDS": "11"},
        {"PTS_DEPENDENCY_TIMEOUT_SECONDS": "private-password"},
        {"PTS_BIND_PORT": "0"},
        {"PTS_BIND_PORT": "65536"},
    ],
)
def test_invalid_configuration_has_only_a_fixed_error(changes):
    with pytest.raises(RuntimeConfigurationError) as error:
        RuntimeSettings.from_environment(env(**changes))
    assert str(error.value) == "CONFIGURATION_INVALID"
    assert "private-password" not in str(error.value)


def test_existing_matching_postgres_aliases_and_member_catalog_are_supported():
    source = env(PTS_PROJECT_WRITERS_FILE="", PTS_PROJECT_MEMBERS_FILE="members.json")
    source["PTS_DATASET_POSTGRES_DSN"] = source["PTS_POSTGRES_DSN"]
    source["PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN"] = source["PTS_POSTGRES_DSN"]
    assert (
        RuntimeSettings.from_environment(source).control_environment(source)[
            "PTS_PROJECT_MEMBERS_FILE"
        ]
        == "members.json"
    )


@pytest.mark.parametrize("duplicate", [False, True])
def test_invalid_or_ambiguous_writer_catalog_refuses_app_construction(tmp_path, duplicate):
    from pts_platform.runtime import app_from_environment

    path = tmp_path / "writers.json"
    if duplicate:
        path.write_text(
            '[{"token_sha256":"'
            + "0" * 64
            + '","token_sha256":"'
            + "1" * 64
            + '","projects":["p"]}]'
        )
    else:
        path.write_text('[{"token_sha256":"private-password","projects":["p"]}]')
    with pytest.raises(RuntimeConfigurationError) as error:
        app_from_environment(env(PTS_PROJECT_WRITERS_FILE=str(path)))
    assert str(error.value) == "CONFIGURATION_INVALID"


def test_runtime_rejects_even_empty_legacy_approval_file(tmp_path):
    from pts_platform.runtime import app_from_environment

    writers = tmp_path / "writers.json"
    writers.write_text('[{"token_sha256":"' + "0" * 64 + '","projects":["p"]}]')
    approvals = tmp_path / "approvals.json"
    approvals.write_text("[]")
    with pytest.raises(RuntimeConfigurationError, match="^CONFIGURATION_INVALID$"):
        app_from_environment(
            env(PTS_PROJECT_WRITERS_FILE=str(writers), PTS_EXECUTION_APPROVALS_FILE=str(approvals))
        )
