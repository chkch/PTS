"""Profile discovery cannot read parameter or control connections."""

from pts_platform.datasets import serial_input


def test_serial_profile_discovery_does_not_open_a_dataset(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("profile discovery attempted a dataset connection")

    monkeypatch.setenv("PTS_RUNNER_DATASET_DSN", "private-parameter-connection")
    monkeypatch.setattr(serial_input, "PostgresDatasetVersionStore", forbidden)
    monkeypatch.setattr(serial_input.sys, "argv", ["serial_input", "--runtime-profile"])
    serial_input.main()
    captured = capsys.readouterr()
    assert captured.out == "pts-serial-runtime-v1\n" and captured.err == ""
