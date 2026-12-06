"""Tests for the progress reporter."""

import io

from repohub.progress import BAR_WIDTH, Progress


def test_plain_output_prints_one_line_per_item():
    out = io.StringIO()
    progress = Progress(2, stream=out, tty=False)
    progress.start("owner/a")
    progress.finish("ok")
    progress.start("owner/b")
    progress.finish("error: boom", notable=True)
    progress.close()

    assert out.getvalue() == "[1/2] owner/a... ok\n[2/2] owner/b... error: boom\n"


def test_tty_redraws_one_line_and_prints_only_notable_results():
    out = io.StringIO()
    progress = Progress(2, stream=out, tty=True)
    progress.start("owner/a")
    progress.finish("ok")
    progress.start("owner/b")
    progress.finish("error: boom", notable=True)
    progress.close()

    text = out.getvalue()
    lines = text.split("\n")
    # The routine result never gets a line of its own; the notable one does.
    assert "ok" not in text
    assert lines[0].endswith("owner/b: error: boom")
    # The final draw shows a full bar before close clears the line.
    assert f"[{'#' * BAR_WIDTH}] 2/2 owner/b" in lines[1]
    assert lines[1].endswith("\r\x1b[K")


def test_disabled_prints_nothing():
    out = io.StringIO()
    progress = Progress(1, enabled=False, stream=out, tty=True)
    progress.start("owner/a")
    progress.finish("error", notable=True)
    progress.close()

    assert out.getvalue() == ""


def test_empty_total_draws_without_dividing_by_zero():
    out = io.StringIO()
    Progress(0, stream=out, tty=True)._draw(0)

    assert f"[{'#' * BAR_WIDTH}] 0/0" in out.getvalue()


def test_context_manager_clears_the_bar_when_the_loop_raises():
    out = io.StringIO()
    try:
        with Progress(2, stream=out, tty=True) as progress:
            progress.start("owner/a")
            raise RuntimeError("boom")
    except RuntimeError:
        pass

    assert out.getvalue().endswith("owner/a\r\x1b[K")


def test_context_manager_ends_an_unfinished_plain_line():
    out = io.StringIO()
    try:
        with Progress(2, stream=out, tty=False) as progress:
            progress.start("owner/a")
            raise RuntimeError("boom")
    except RuntimeError:
        pass

    assert out.getvalue() == "[1/2] owner/a... \n"
