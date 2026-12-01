"""`agentrel apply` accepts folders as well as files."""

from pathlib import Path
from typing import Any

from agentrel_cli import main as cli
from typer.testing import CliRunner


class FakeApi:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def put(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(body["yaml"])
        slug = body["yaml"].split("id: ", 1)[1].split()[0]
        return {"slug": slug, "latest_version": 1, "new_version": True}


def run(monkeypatch, args: list[str]) -> tuple[Any, FakeApi]:
    fake = FakeApi()
    monkeypatch.setattr(cli.Api, "connect", staticmethod(lambda url, key: fake))
    res = CliRunner().invoke(cli.app, ["--api-key", "k", "apply", *args])
    return res, fake


def test_apply_folder_applies_every_yaml_file_in_order(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "b.yaml").write_text("id: second\n")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "c.yml").write_text("id: third\n")
    (tmp_path / "a.yaml").write_text("id: first\n")
    (tmp_path / "notes.md").write_text("not a scenario")
    res, fake = run(monkeypatch, [str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert [y.split()[1] for y in fake.sent] == ["first", "second", "third"]


def test_apply_reports_a_missing_path_without_a_traceback(tmp_path: Path, monkeypatch) -> None:
    res, fake = run(monkeypatch, [str(tmp_path / "nope.yaml")])
    assert res.exit_code != 0
    assert "does not exist" in res.output
    assert "Traceback" not in res.output
    assert fake.sent == []
