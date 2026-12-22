from __future__ import annotations

from processor import cli


def test_repair_thumbnails_command_dispatches_to_separate_runner(monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["processor.cli", "repair-thumbnails"])
    monkeypatch.setattr(cli, "_run_thumbnail_repairs", lambda: 7)

    assert cli.main() == 7


def test_thumbnail_repair_list_failure_is_reported_as_failure(capsys):
    class FailedClient:
        def list_thumbnail_repairs(self, *, limit: int):
            assert limit == 50
            raise RuntimeError("Worker repair route is unavailable")

    assert cli._repair_failed_thumbnail_media(FailedClient()) == (0, 1, 0)
    assert "thumbnail_repair_list_failed=RuntimeError" in capsys.readouterr().err


def test_thumbnail_repair_reports_empty_queue_without_mtproto():
    class EmptyClient:
        def list_thumbnail_repairs(self, *, limit: int):
            assert limit == 50
            return []

    assert cli._repair_failed_thumbnail_media(EmptyClient()) == (0, 0, 0)
