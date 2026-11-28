"""The ``file`` adapter of SecretSource reads one file per secret, in a folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from m3_core import SecretSource
from m3_core.adapters import load
from m3_cred_authz.file_secrets import FileSecretSource


def test_file_is_the_adapter_picked_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "anthropic-api-key").write_text("sk-ant-real\n")
    monkeypatch.setenv("M3_SECRETS_DIR", str(tmp_path))

    source = load(SecretSource, {})()

    assert isinstance(source, FileSecretSource)
    assert source.get("anthropic-api-key") == "sk-ant-real"


def test_a_replaced_file_is_read_at_the_next_call(tmp_path: Path) -> None:
    source = FileSecretSource(tmp_path)
    (tmp_path / "key").write_text("one")
    assert source.get("key") == "one"
    (tmp_path / "key").write_text("two")
    assert source.get("key") == "two"


@pytest.mark.parametrize("name", ["absent", "../outside", "/etc/passwd", ".hidden", "a/b", ""])
def test_a_name_outside_the_folder_is_no_secret(tmp_path: Path, name: str) -> None:
    (tmp_path.parent / "outside").write_text("not a secret")
    (tmp_path / ".hidden").write_text("not a secret")
    with pytest.raises(KeyError):
        FileSecretSource(tmp_path).get(name)
