"""Tests for the large_image_server command line."""

import sys

import pytest

from large_image_server import __main__ as cli
from large_image_server.config import get_settings


@pytest.fixture
def run_cli(monkeypatch):
    """Run the command with the given options, without starting a server."""
    import uvicorn

    monkeypatch.setattr(uvicorn, 'run', lambda *args, **kwargs: None)

    def run(*options: str) -> int:
        monkeypatch.setattr(sys, 'argv', ['large_image_server', *options])
        return cli.main()

    return run


class TestImageDir:
    def test_environment_variable_is_the_default(self, run_cli, monkeypatch, tmp_path):
        """The Docker image sets the variable and starts the command with no option."""
        monkeypatch.setenv('LARGE_IMAGE_SERVER_IMAGE_DIR', str(tmp_path))

        assert run_cli() == 0
        assert get_settings().image_dir == tmp_path.resolve()

    def test_option_wins_over_environment_variable(self, run_cli, monkeypatch, tmp_path):
        from_env = tmp_path / 'from-env'
        from_option = tmp_path / 'from-option'
        from_env.mkdir()
        from_option.mkdir()
        monkeypatch.setenv('LARGE_IMAGE_SERVER_IMAGE_DIR', str(from_env))

        assert run_cli('--image-dir', str(from_option)) == 0
        assert get_settings().image_dir == from_option.resolve()

    def test_current_directory_without_either(self, run_cli, monkeypatch, tmp_path):
        monkeypatch.delenv('LARGE_IMAGE_SERVER_IMAGE_DIR', raising=False)
        monkeypatch.chdir(tmp_path)

        assert run_cli() == 0
        assert get_settings().image_dir == tmp_path.resolve()

    def test_missing_directory_is_an_error(self, run_cli, monkeypatch, tmp_path):
        monkeypatch.setenv('LARGE_IMAGE_SERVER_IMAGE_DIR', str(tmp_path / 'absent'))

        assert run_cli() == 1
