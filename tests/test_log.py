"""Tests for resources/log.py - logging configuration and helpers."""

import io
import json
import logging
import os
from configparser import RawConfigParser
from logging.handlers import RotatingFileHandler
from unittest.mock import patch

import pytest

from resources.daemon.context import JobContextFilter, clear_job_id, set_job_id
from resources.log import (
  ColorFormatter,
  JSONFormatter,
  _apply_color_formatters,
  _apply_job_context_filter,
  _apply_json_formatter,
  checkLoggingConfig,
  defaults,
)


class TestCheckLoggingConfig:
  def test_creates_config_when_missing(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    assert not os.path.exists(configfile)
    checkLoggingConfig(configfile)
    assert os.path.exists(configfile)
    config = RawConfigParser()
    config.read(configfile)
    for section in defaults:
      assert config.has_section(section)
      for key in defaults[section]:
        assert config.has_option(section, key)

  def test_updates_existing_config_with_missing_sections(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    config.add_section("loggers")
    config.set("loggers", "keys", "root, manual, daemon")
    with open(configfile, "w") as f:
      config.write(f)
    checkLoggingConfig(configfile)
    config2 = RawConfigParser()
    config2.read(configfile)
    assert config2.has_section("handlers")
    assert config2.has_section("formatters")

  def test_removes_syslog_handler(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    for s in defaults:
      config.add_section(s)
      for k in defaults[s]:
        config.set(s, k, str(defaults[s][k]))
    config.set("handlers", "keys", "consoleHandler, sysLogHandler")
    with open(configfile, "w") as f:
      config.write(f)
    checkLoggingConfig(configfile)
    config2 = RawConfigParser()
    config2.read(configfile)
    assert "sysLogHandler" not in config2.get("handlers", "keys")

  def test_removes_legacy_file_handler(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    for s in defaults:
      config.add_section(s)
      for k in defaults[s]:
        config.set(s, k, str(defaults[s][k]))
    # Simulate a legacy config with fileHandler wired in
    config.set("handlers", "keys", "consoleHandler, fileHandler")
    config.add_section("handler_fileHandler")
    config.set("handler_fileHandler", "class", "handlers.RotatingFileHandler")
    config.set("handler_fileHandler", "args", "('sma.log', 'a', 100000, 3)")
    config.set("logger_root", "handlers", "consoleHandler, fileHandler")
    with open(configfile, "w") as f:
      config.write(f)
    checkLoggingConfig(configfile)
    config2 = RawConfigParser()
    config2.read(configfile)
    assert "fileHandler" not in config2.get("handlers", "keys")
    assert not config2.has_section("handler_fileHandler")
    assert "fileHandler" not in config2.get("logger_root", "handlers")

  def test_no_file_handler_in_fresh_config(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    checkLoggingConfig(configfile)
    config = RawConfigParser()
    config.read(configfile)
    assert "fileHandler" not in config.get("handlers", "keys")
    assert not config.has_section("handler_fileHandler")

  def test_strips_trailing_commas(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    for s in defaults:
      config.add_section(s)
      for k in defaults[s]:
        config.set(s, k, str(defaults[s][k]))
    config.set("handlers", "keys", "consoleHandler, ")
    with open(configfile, "w") as f:
      config.write(f)
    checkLoggingConfig(configfile)
    config2 = RawConfigParser()
    config2.read(configfile)
    val = config2.get("handlers", "keys")
    assert not val.endswith(",")
    assert not val.endswith(" ")

  def test_migrates_stream_daemon_handler_to_rotating_file_handler(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    for s in defaults:
      config.add_section(s)
      for k in defaults[s]:
        config.set(s, k, str(defaults[s][k]))
    config.set("handler_daemonHandler", "class", "StreamHandler")
    with open(configfile, "w") as f:
      config.write(f)

    checkLoggingConfig(configfile, logs_dir=str(tmp_path / "logs"))

    config2 = RawConfigParser()
    config2.read(configfile)
    assert config2.get("handler_daemonHandler", "class") == "handlers.RotatingFileHandler"
    assert "daemon.log" in config2.get("handler_daemonHandler", "args")

  def test_idempotent_on_complete_config(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    checkLoggingConfig(configfile)
    checkLoggingConfig(configfile)


class TestGetLogger:
  def test_returns_logger_with_custom_path(self, tmp_path):
    from resources.log import getLogger

    logger = getLogger("test", custompath=str(tmp_path))
    assert logger is not None
    assert logger.name == "test"
    configpath = os.path.join(str(tmp_path), "config")
    assert os.path.isdir(configpath)

  def test_returns_logger_with_file_custom_path(self, tmp_path):
    from resources.log import getLogger

    fakefile = str(tmp_path / "somefile.txt")
    logger = getLogger("test2", custompath=fakefile)
    assert logger is not None


class TestGetLoggerUnwritableRoot:
  def _deny_root(self, monkeypatch, root):
    real = os.makedirs

    def fake(path, *a, **k):
      if os.path.abspath(str(path)).startswith(os.path.realpath(str(root))) or str(path).startswith(str(root)):
        raise PermissionError(13, "Permission denied", str(path))
      return real(path, *a, **k)

    monkeypatch.setattr(os, "makedirs", fake)

  def test_falls_back_to_tmp_when_root_unwritable(self, tmp_path, monkeypatch):
    from resources.log import getLogger

    root = tmp_path / "ro"
    root.mkdir()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp))
    self._deny_root(monkeypatch, root)
    logger = getLogger("ro-test", custompath=str(root))
    logger.info("usable")
    assert list(root.iterdir()) == []
    assert list(tmp.glob("sma-ng-*/config/logging.ini"))

  def test_never_raises_when_fallback_also_fails(self, tmp_path, monkeypatch):
    from resources.log import getLogger

    def boom(*a, **k):
      raise PermissionError(13, "denied")

    monkeypatch.setattr(os, "makedirs", boom)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "nope"))
    assert getLogger("ro-test2", custompath=str(tmp_path / "x")).name == "ro-test2"


class TestGetLoggerFallbackHardening:
  def _setup(self, tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp))
    return root, tmp

  def test_fileconfig_oserror_falls_back(self, tmp_path, monkeypatch):
    import resources.log as rl

    root, tmp = self._setup(tmp_path, monkeypatch)
    rl.getLogger("pre", custompath=str(root))  # existing, current ini
    real = rl.fileConfig
    calls = []

    def fake(path, *a, **k):
      calls.append(path)
      if len(calls) == 1:
        raise PermissionError(13, "denied", path)
      return real(path, *a, **k)

    monkeypatch.setattr(rl, "fileConfig", fake)
    logger = rl.getLogger("fc", custompath=str(root))
    assert logger.name == "fc"
    assert len(calls) == 2 and str(tmp) in calls[1]

  def test_unwritable_existing_ini_falls_back(self, tmp_path, monkeypatch):
    import builtins

    import resources.log as rl

    root, tmp = self._setup(tmp_path, monkeypatch)
    cfg = root / "config"
    cfg.mkdir()
    (cfg / "logging.ini").write_text("[loggers]\nkeys=root\n")
    real = builtins.open

    def fake(path, mode="r", *a, **k):
      if "w" in mode and str(path).startswith(str(root)):
        raise PermissionError(13, "denied", str(path))
      return real(path, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", fake)
    assert rl.getLogger("uw", custompath=str(root)).name == "uw"
    assert list(tmp.glob("sma-ng-*/config/logging.ini"))

  def test_foreign_fallback_dir_uses_mkdtemp(self, tmp_path, monkeypatch):
    import resources.log as rl

    root, tmp = self._setup(tmp_path, monkeypatch)
    evil = tmp_path / "evil"
    evil.mkdir()
    (tmp / ("sma-ng-%s" % os.getuid())).symlink_to(evil)
    monkeypatch.setattr(os, "makedirs", self._deny(os.makedirs, root))
    assert rl.getLogger("fd", custompath=str(root)).name == "fd"
    assert list(evil.iterdir()) == []
    assert list(tmp.glob("sma-ng-*/config/logging.ini"))

  def _deny(self, real, root):
    def fake(path, *a, **k):
      if str(path).startswith(str(root)):
        raise PermissionError(13, "denied", str(path))
      return real(path, *a, **k)

    return fake

  def test_fallback_dir_is_private(self, tmp_path, monkeypatch):
    import resources.log as rl

    root, tmp = self._setup(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "makedirs", self._deny(os.makedirs, root))
    rl.getLogger("pd", custompath=str(root))
    d = next(tmp.glob("sma-ng-*"))
    assert (d.stat().st_mode & 0o022) == 0

  def test_last_resort_has_handler(self, tmp_path, monkeypatch):
    import resources.log as rl

    monkeypatch.setattr(os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "d")))
    monkeypatch.setattr("tempfile.mkdtemp", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "d")))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "nope"))
    root_logger = logging.getLogger()
    saved = root_logger.handlers[:]
    root_logger.handlers = []
    try:
      logger = rl.getLogger("lr", custompath=str(tmp_path / "x"))
      assert logger.hasHandlers()
    finally:
      for h in root_logger.handlers:
        if h not in saved:
          root_logger.removeHandler(h)
      root_logger.handlers = saved


class TestJobContextFilter:
  def test_default_job_id_is_dash(self):
    filt = JobContextFilter()
    record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
    filt.filter(record)
    assert record.job_id == "-"  # type: ignore[attr-defined]

  def test_set_job_id_injects_into_record(self):
    filt = JobContextFilter()
    token = set_job_id(42)
    try:
      record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
      filt.filter(record)
      assert record.job_id == "42"  # type: ignore[attr-defined]
    finally:
      clear_job_id(token)

  def test_clear_job_id_restores_default(self):
    filt = JobContextFilter()
    token = set_job_id(99)
    clear_job_id(token)
    record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
    filt.filter(record)
    assert record.job_id == "-"  # type: ignore[attr-defined]

  def test_filter_always_returns_true(self):
    filt = JobContextFilter()
    record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
    assert filt.filter(record) is True

  def test_context_isolation_between_set_calls(self):
    filt = JobContextFilter()
    token1 = set_job_id(1)
    token2 = set_job_id(2)
    record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
    filt.filter(record)
    assert record.job_id == "2"  # type: ignore[attr-defined]
    clear_job_id(token2)
    record2 = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
    filt.filter(record2)
    assert record2.job_id == "1"  # type: ignore[attr-defined]
    clear_job_id(token1)


class _TTYStream(io.StringIO):
  def isatty(self):
    return True


class _NonTTYStream(io.StringIO):
  def isatty(self):
    return False


class TestColorFormatterHelpers:
  def test_color_formatter_wraps_warning_and_error(self):
    warning_formatter = ColorFormatter("%(message)s")
    warning_record = logging.LogRecord("test", logging.WARNING, "", 0, "warn", (), None)
    assert warning_formatter.format(warning_record).startswith("\033[33m")

    error_record = logging.LogRecord("test", logging.ERROR, "", 0, "boom", (), None)
    assert warning_formatter.format(error_record).startswith("\033[31m")

  def test_color_formatter_leaves_info_uncolored(self):
    formatter = ColorFormatter("%(message)s")
    record = logging.LogRecord("test", logging.INFO, "", 0, "plain", (), None)
    assert formatter.format(record) == "plain"

  def test_apply_color_formatters_updates_tty_stream_handlers_only(self):
    root_handler = logging.StreamHandler(_TTYStream())
    root_handler.setFormatter(logging.Formatter("%(message)s"))
    child_handler = logging.StreamHandler(_TTYStream())
    child_handler.setFormatter(logging.Formatter("%(levelname)s:%(message)s"))
    non_tty_handler = logging.StreamHandler(_NonTTYStream())
    non_tty_handler.setFormatter(logging.Formatter("%(message)s"))

    child_logger = logging.getLogger("test.color.child")
    child_logger.handlers = [child_handler, non_tty_handler]

    with patch.object(logging.root, "handlers", [root_handler]):
      with patch.dict(logging.Logger.manager.loggerDict, {"test.color.child": child_logger}, clear=False):
        _apply_color_formatters()

    assert isinstance(root_handler.formatter, ColorFormatter)
    assert isinstance(child_handler.formatter, ColorFormatter)
    assert not isinstance(non_tty_handler.formatter, ColorFormatter)

  def test_apply_job_context_filter_is_idempotent(self):
    # JobContextFilter is now attached at the handler level so %(job_id)s
    # resolves on every handler (console, manual CLI, daemon file) — not
    # just on records originated at the DAEMON logger.
    handler = logging.StreamHandler(_NonTTYStream())
    daemon_logger = logging.getLogger("DAEMON")
    original_handlers = list(daemon_logger.handlers)
    daemon_logger.handlers = [handler]
    try:
      _apply_job_context_filter()
      _apply_job_context_filter()
      job_filters = [f for f in handler.filters if isinstance(f, JobContextFilter)]
      assert len(job_filters) == 1
    finally:
      daemon_logger.handlers = original_handlers

  @pytest.mark.skipif(JSONFormatter is None, reason="python-json-logger not installed")
  def test_apply_json_formatter_updates_rotating_file_handler(self, tmp_path):
    daemon_logger = logging.getLogger("DAEMON")
    original_handlers = list(daemon_logger.handlers)
    handler = RotatingFileHandler(str(tmp_path / "daemon.log"))
    handler.setFormatter(logging.Formatter("%(message)s"))
    daemon_logger.handlers = [handler]
    try:
      _apply_json_formatter()
      assert isinstance(handler.formatter, JSONFormatter)
    finally:
      daemon_logger.handlers = original_handlers
      handler.close()

  def test_apply_json_formatter_returns_when_unavailable(self):
    with patch("resources.log.JSONFormatter", None):
      _apply_json_formatter()


class TestDaemonLogFixture:
  def test_daemon_log_captures_daemon_logger(self, daemon_log):
    logger = logging.getLogger("DAEMON")
    logger.info("hello from daemon")
    assert "hello from daemon" in daemon_log.text

  def test_daemon_log_captures_child_logger(self, daemon_log):
    logger = logging.getLogger("DAEMON.myconfig")
    logger.warning("child logger message")
    assert "child logger message" in daemon_log.text

  def test_daemon_log_records_have_correct_level(self, daemon_log):
    logger = logging.getLogger("DAEMON")
    logger.error("something went wrong")
    errors = [r for r in daemon_log.records if r.levelno == logging.ERROR]
    assert any("something went wrong" in r.getMessage() for r in errors)


class TestJSONFormatter:
  @pytest.mark.skipif(JSONFormatter is None, reason="python-json-logger not installed")
  def test_emits_valid_json(self):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    logger = logging.getLogger("test.json_formatter")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
      logger.info("hello json")
    finally:
      logger.removeHandler(handler)
    output = stream.getvalue().strip()
    record = json.loads(output)
    assert record["message"] == "hello json"
    assert record["level"] == "INFO"

  @pytest.mark.skipif(JSONFormatter is None, reason="python-json-logger not installed")
  def test_includes_job_id_from_extra(self):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    logger = logging.getLogger("test.json_job_id")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
      logger.info("job started", extra={"job_id": 42, "path": "/media/foo.mkv"})
    finally:
      logger.removeHandler(handler)
    record = json.loads(stream.getvalue().strip())
    assert record["job_id"] == 42
    assert record["path"] == "/media/foo.mkv"

  @pytest.mark.skipif(JSONFormatter is None, reason="python-json-logger not installed")
  def test_each_line_is_valid_json(self):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    logger = logging.getLogger("test.json_ndjson")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
      logger.info("line one")
      logger.warning("line two")
      logger.error("line three")
    finally:
      logger.removeHandler(handler)
    lines = [l for l in stream.getvalue().splitlines() if l.strip()]
    assert len(lines) == 3
    for line in lines:
      record = json.loads(line)
      assert "message" in record
      assert "level" in record


class TestCheckLoggingConfigMigratesFormat:
  def test_migrates_daemon_formatter_to_include_job_id(self, tmp_path):
    configfile = str(tmp_path / "logging.ini")
    config = RawConfigParser()
    for s in defaults:
      config.add_section(s)
      for k in defaults[s]:
        config.set(s, k, str(defaults[s][k]))
    # Simulate an old config without %(job_id)s in the format
    config.set("formatter_daemonFormatter", "format", "%(asctime)s [%(levelname)s] %(message)s")
    with open(configfile, "w") as f:
      config.write(f)
    checkLoggingConfig(configfile)
    config2 = RawConfigParser()
    config2.read(configfile)
    assert "%(job_id)s" in config2.get("formatter_daemonFormatter", "format")
