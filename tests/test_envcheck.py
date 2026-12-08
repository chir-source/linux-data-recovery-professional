"""Phase 1 tests: environment self-check."""

from app.core.envcheck import check_tool, run_env_check


def test_env_check_reports_python_and_pyside():
    report = run_env_check()
    assert report.python_version.startswith("3.")
    # PySide6 is installed in the dev venv; if it were missing the UI
    # could not run at all, so the check must report it honestly.
    assert report.pyside6_version is not None


def test_env_check_lists_all_expected_tools():
    report = run_env_check()
    names = {t.name for t in report.tools}
    assert "smartctl" in names
    assert "photorec" in names
    assert "fls (Sleuth Kit)" in names
    assert "ddrescue" in names
    assert len(report.tools) == 12


def test_check_tool_reports_missing_tool():
    status = check_tool("no-such-tool", "definitely-not-a-real-command-xyz", ("--version",), "test")
    assert status.found is False
    assert status.version == ""


def test_check_tool_reports_present_tool():
    status = check_tool("lsblk", "lsblk", ("--version",), "test")
    assert status.found is True
    assert status.version != ""
