"""Schema-level tests for resources.config_schema and the daemon's secret
redaction. The bulk of pydantic / loader behaviour (extra-keys warn, hard
type-fail, routing→service cross-ref) is covered by ``test_config_loader``;
this module focuses on the secrets contract that lives in
``resources.daemon.constants`` + ``resources.daemon.config._strip_secrets``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from resources.config_schema import SmaConfig
from resources.daemon.config import _strip_secrets
from resources.daemon.constants import SECRET_KEYS, SERVICE_SECRET_FIELDS


class TestTrustedNetworks:
  def test_accepts_cidrs_and_hosts_in_kebab_case(self):
    cfg = SmaConfig.model_validate({"daemon": {"trusted-networks": ["10.30.0.0/16", "192.168.1.20"]}})
    assert cfg.daemon.trusted_networks == ["10.30.0.0/16", "192.168.1.20/32"]

  def test_host_bits_set_are_normalised(self):
    cfg = SmaConfig.model_validate({"daemon": {"trusted_networks": ["10.30.10.40/16"]}})
    assert cfg.daemon.trusted_networks == ["10.30.0.0/16"]

  def test_rejects_invalid_network(self):
    with pytest.raises(ValidationError, match="trusted-networks"):
      SmaConfig.model_validate({"daemon": {"trusted-networks": ["10.30.0.0/99"]}})

  def test_default_is_empty(self):
    assert SmaConfig.model_validate({}).daemon.trusted_networks == []

  def test_scalar_string_becomes_single_entry(self):
    cfg = SmaConfig.model_validate({"daemon": {"trusted-networks": "10.30.0.0/16"}})
    assert cfg.daemon.trusted_networks == ["10.30.0.0/16"]


class TestAllowedHosts:
  def test_names_are_lowercased_and_trailing_dot_dropped(self):
    cfg = SmaConfig.model_validate({"daemon": {"allowed-hosts": ["SMA.Example.lan.", "sma-ng"]}})
    assert cfg.daemon.allowed_hosts == ["sma.example.lan", "sma-ng"]

  def test_default_is_empty(self):
    assert SmaConfig.model_validate({}).daemon.allowed_hosts == []

  def test_scalar_string_becomes_single_entry(self):
    assert SmaConfig.model_validate({"daemon": {"allowed-hosts": "sma.lan"}}).daemon.allowed_hosts == ["sma.lan"]

  @pytest.mark.parametrize("bad", ["http://sma.lan", "sma.lan:8585", "", "sma lan", ["nested"]])
  def test_rejects_entries_that_are_not_bare_host_names(self, bad):
    with pytest.raises(ValidationError, match="allowed-hosts"):
      SmaConfig.model_validate({"daemon": {"allowed-hosts": [bad]}})

  def test_rejects_wildcards(self):
    with pytest.raises(ValidationError, match="wildcards are not supported"):
      SmaConfig.model_validate({"daemon": {"allowed-hosts": ["*.example.lan"]}})

  @pytest.mark.parametrize("ip", ["10.30.10.40", "::1"])
  def test_rejects_ip_literals(self, ip):
    with pytest.raises(ValidationError, match="IP addresses always pass"):
      SmaConfig.model_validate({"daemon": {"allowed-hosts": [ip]}})

  def test_idna_names_are_normalised_to_punycode(self):
    cfg = SmaConfig.model_validate({"daemon": {"allowed-hosts": ["Bücher.example"]}})
    assert cfg.daemon.allowed_hosts == ["xn--bcher-kva.example"]

  def test_rejects_invalid_idna_name(self):
    with pytest.raises(ValidationError, match="allowed-hosts"):
      SmaConfig.model_validate({"daemon": {"allowed-hosts": ["a" * 70 + ".lan"]}})

  def test_rejects_non_list(self):
    with pytest.raises(ValidationError, match="allowed-hosts"):
      SmaConfig.model_validate({"daemon": {"allowed-hosts": {"a": 1}}})


class TestSecretRedaction:
  def test_daemon_secrets_redacted(self):
    data = {
      "daemon": {
        "api_key": "topsecret",
        "db_url": "postgres://u:p@h/db",
        "username": "admin",
        "password": "hunter2",
        "node_id": "uuid-xyz",
        "host": "0.0.0.0",  # non-secret stays
      },
    }
    redacted = _strip_secrets(data)
    for key in SECRET_KEYS:
      assert key not in redacted["daemon"], f"{key} should be stripped"
    assert redacted["daemon"]["host"] == "0.0.0.0"

  def test_service_instance_secrets_redacted(self):
    data = {
      "services": {
        "sonarr": {
          "main": {"url": "http://x", "apikey": "leak1", "rescan": True},
          "kids": {"url": "http://y", "apikey": "leak2"},
        },
        "plex": {"main": {"url": "http://z", "token": "leak3"}},
        "autoscan": {"main": {"url": "http://a", "username": "u", "password": "leak4"}},
      },
    }
    redacted = _strip_secrets(data)
    for instance in redacted["services"]["sonarr"].values():
      for f in SERVICE_SECRET_FIELDS:
        assert f not in instance
      assert "url" in instance  # non-secret stays
    assert "token" not in redacted["services"]["plex"]["main"]
    assert "password" not in redacted["services"]["autoscan"]["main"]
    assert redacted["services"]["autoscan"]["main"]["url"] == "http://a"

  def test_redaction_is_non_destructive(self):
    """_strip_secrets returns a deep copy — original input is unchanged."""
    data = {"daemon": {"api_key": "x"}, "services": {"sonarr": {"main": {"apikey": "y"}}}}
    _ = _strip_secrets(data)
    assert data["daemon"]["api_key"] == "x"
    assert data["services"]["sonarr"]["main"]["apikey"] == "y"

  def test_handles_missing_blocks_gracefully(self):
    """Empty/partial inputs don't raise."""
    assert _strip_secrets({}) == {}
    assert _strip_secrets({"daemon": {}}) == {"daemon": {}}
    assert _strip_secrets({"services": {}}) == {"services": {}}


class TestSchemaDefaultsContract:
  """Spot-check that schema defaults match the documented operator-facing
  defaults — these values are quoted across docs and any drift is a public
  API change that needs a migration note.
  """

  def test_daemon_defaults(self):
    cfg = SmaConfig()
    assert cfg.daemon.host == "0.0.0.0"
    assert cfg.daemon.port == 8585
    assert cfg.daemon.workers == 4
    assert cfg.daemon.smoke_test is True
    assert cfg.daemon.media_extensions[:3] == [".mkv", ".m4v", ".avi"]
    assert ".mp4" not in cfg.daemon.media_extensions

  def test_job_dedupe_window_default_and_bounds(self):
    assert SmaConfig().daemon.job_dedupe_window_seconds == 21600
    assert SmaConfig(daemon={"job_dedupe_window_seconds": 0}).daemon.job_dedupe_window_seconds == 0
    with pytest.raises(ValidationError):
      SmaConfig(daemon={"job_dedupe_window_seconds": -1})

  def test_job_retention_days_default_and_bounds(self):
    assert SmaConfig().daemon.job_retention_days == 0
    assert SmaConfig(daemon={"job_retention_days": 0}).daemon.job_retention_days == 0
    with pytest.raises(ValidationError):
      SmaConfig(daemon={"job_retention_days": -1})

  def test_job_retention_days_kebab_alias_parses(self):
    cfg = SmaConfig.model_validate({"daemon": {"job-retention-days": 7}})
    assert cfg.daemon.job_retention_days == 7

  def test_job_dedupe_window_kebab_alias_parses(self):
    cfg = SmaConfig.model_validate({"daemon": {"job-dedupe-window-seconds": 90}})
    assert cfg.daemon.job_dedupe_window_seconds == 90

  def test_audit_skip_dirs_default_excludes_plex_owned_dirs(self):
    # Plex Media Optimizer output must never be probed: mid-write files have
    # no moov atom and flag as false ffprobe_failed findings, and the
    # auto-fix/--recycle-failed paths could then act on Plex-owned media.
    cfg = SmaConfig()
    assert "Plex Versions" in cfg.daemon.audit.skip_dirs
    assert "Extras" in cfg.daemon.audit.skip_dirs

  def test_base_defaults(self):
    cfg = SmaConfig()
    assert cfg.base.converter.ffmpeg == "ffmpeg"
    assert cfg.base.video.codec == ["h265"]
    assert cfg.base.audio.codec == ["ac3"]
    assert cfg.base.metadata.tag is True
    assert cfg.base.permissions.chmod == "0664"

  def test_chmod_octal_int_777_is_not_decimal_1411(self):
    # Operators reach for `mode: 777` meaning rwxrwxrwx (octal 0o777).
    # The validator must store that as "0777" so int("0777", 8) → 0o777,
    # not 0o1411 which would leave files unwritable.
    cfg = SmaConfig.model_validate({"base": {"permissions": {"mode": 777}}})
    assert cfg.base.permissions.chmod == "0777"
    assert int(cfg.base.permissions.chmod, 8) == 0o777

  def test_chmod_octal_int_664(self):
    cfg = SmaConfig.model_validate({"base": {"permissions": {"chmod": 664}}})
    assert cfg.base.permissions.chmod == "0664"
    assert int(cfg.base.permissions.chmod, 8) == 0o664

  def test_chmod_string_passthrough(self):
    cfg = SmaConfig.model_validate({"base": {"permissions": {"chmod": "0664"}}})
    assert cfg.base.permissions.chmod == "0664"

  def test_chmod_rejects_non_octal_digit(self):
    # `999` looks like a mode but has decimal-only digits; reject it
    # instead of silently producing a nonsense bit pattern.
    with pytest.raises(Exception, match="octal"):
      SmaConfig.model_validate({"base": {"permissions": {"mode": 999}}})

  def test_mode_alias_does_not_warn_as_unknown(self, caplog):
    import logging

    from resources.config_loader import ConfigLoader

    loader = ConfigLoader()
    cfg = SmaConfig.model_validate({"base": {"permissions": {"mode": 664}}})
    with caplog.at_level(logging.WARNING):
      loader._warn_extras(cfg, "")
    assert not any("base.permissions.mode" in r.message for r in caplog.records)

  def test_routing_rule_requires_dotted_service_ref(self):
    with pytest.raises(Exception, match=r"<type>\.<instance>"):
      SmaConfig.model_validate(
        {
          "services": {"sonarr": {"main": {"url": "http://x"}}},
          "daemon": {"routing": [{"match": "/tv", "services": ["sonarr"]}]},
        }
      )

  def test_routing_accepts_autoscan_reference(self):
    cfg = SmaConfig.model_validate(
      {
        "services": {"autoscan": {"main": {"url": "http://localhost:3030"}}},
        "daemon": {"routing": [{"match": "/tv", "services": ["autoscan.main"]}]},
      }
    )
    assert "main" in cfg.services.autoscan
    assert cfg.services.autoscan["main"].enabled is True
    assert cfg.services.autoscan["main"].url == "http://localhost:3030"


class TestSafeRetentionDefaults:
  """Retention and cleanup defaults keep data forever."""

  def test_defaults_disable_deletion(self):
    d = SmaConfig().daemon
    assert d.recycle_bin_max_age_days == 0
    assert d.recycle_bin_min_free_gb == 0
    assert d.log_ttl_days == 0
    assert d.node_expiry_days == 0
    assert d.log_delete_after_days == 0
    assert d.job_retention_days == 0
    assert d.storage_clear_on_start is False

  def test_path_config_manager_preload_defaults_match_schema(self):
    from resources.daemon.config import PathConfigManager

    d = SmaConfig().daemon
    pcm = PathConfigManager()
    assert pcm.workers == d.workers
    assert pcm.job_timeout_seconds == d.job_timeout_seconds
    assert pcm.shutdown_grace_seconds == d.shutdown_grace_seconds
    assert pcm.progress_log_interval == d.progress_log_interval
    # smoke_test is deliberately off pre-load: see test_configless_manager_does_not_smoke_test.
    assert pcm.strict_routing == d.strict_routing
    assert pcm.recycle_bin_max_age_days == d.recycle_bin_max_age_days
    assert pcm.recycle_bin_min_free_gb == d.recycle_bin_min_free_gb
    assert pcm.recycle_bin_interval_seconds == d.recycle_bin_interval_seconds
    assert pcm.job_dedupe_window_seconds == d.job_dedupe_window_seconds
    assert pcm.job_retention_days == d.job_retention_days
    assert pcm.media_extensions == frozenset(d.media_extensions)
    assert pcm.log_ttl_days == d.log_ttl_days
    assert pcm.node_expiry_days == d.node_expiry_days
    assert pcm.log_archive_after_days == d.log_archive_after_days
    assert pcm.log_delete_after_days == d.log_delete_after_days
    assert pcm.storage_janitor_interval_seconds == d.storage_janitor_interval_seconds
    assert pcm.storage_janitor_max_age_seconds == d.storage_janitor_max_age_seconds
    assert pcm.storage_clear_on_start == d.storage_clear_on_start
    assert pcm.config_watch == d.config_watch
    assert pcm.audit_settings == d.audit


class TestTrustedNetworksRejectAll:
  @pytest.mark.parametrize("entry", ["0.0.0.0/0", "::/0", "0.0.0.0/0 "])
  def test_rejects_zero_prefix(self, entry):
    with pytest.raises(ValidationError, match="would trust every client"):
      SmaConfig.model_validate({"daemon": {"trusted-networks": [entry]}})

  def test_accepts_narrow_prefix(self):
    cfg = SmaConfig.model_validate({"daemon": {"trusted-networks": ["10.0.0.0/8"]}})
    assert cfg.daemon.trusted_networks == ["10.0.0.0/8"]


class TestDaemonIntegerBounds:
  @pytest.mark.parametrize(
    "daemon",
    [
      {"progress-log-interval": 0},
      {"job-timeout-seconds": -1},
      {"log-ttl-days": -1},
      {"node-expiry-days": -1},
      {"log-delete-after-days": -1},
      {"log-archive-after-days": -1},
      {"recycle-bin-max-age-days": -1},
      {"recycle-bin-min-free-gb": -1},
      {"config-watch": {"interval-seconds": -1}},
      {"config-watch": {"debounce-seconds": -1}},
      {"audit": {"batch-size": 0}},
      {"audit": {"claim-stale-seconds": 0}},
    ],
  )
  def test_invalid_values_fail_validation(self, daemon):
    with pytest.raises(ValidationError):
      SmaConfig.model_validate({"daemon": daemon})

  def test_zero_stays_valid_where_it_means_disabled(self):
    cfg = SmaConfig.model_validate(
      {
        "daemon": {
          "job-timeout-seconds": 0,
          "log-ttl-days": 0,
          "node-expiry-days": 0,
          "log-delete-after-days": 0,
          "log-archive-after-days": 0,
          "recycle-bin-max-age-days": 0,
          "recycle-bin-min-free-gb": 0,
          "config-watch": {"interval-seconds": 0, "debounce-seconds": 0},
        }
      }
    )
    assert cfg.daemon.config_watch.interval_seconds == 0


class TestServiceUrlValidation:
  @pytest.mark.parametrize("kind", ["sonarr", "radarr", "plex", "emby", "jellyfin", "autoscan"])
  @pytest.mark.parametrize("url", ["sonarr:8989", "localhost:8989", "//host:8989", "ftp://host", "http://", "http://host:notaport"])
  def test_rejects_bad_urls(self, kind, url):
    with pytest.raises(ValidationError, match="url"):
      SmaConfig.model_validate({"services": {kind: {"main": {"url": url}}}})

  def test_accepts_http_urls_with_webroot_and_ipv6(self):
    cfg = SmaConfig.model_validate({"services": {"sonarr": {"a": {"url": "http://[::1]:8989/sonarr"}, "b": {"url": "https://s.example"}}}})
    assert cfg.services.sonarr["a"].url == "http://[::1]:8989/sonarr"


class TestArrProjection:
  def _instances(self, services):
    from resources.readsettings import ReadSettings

    cfg = SmaConfig.model_validate({"services": services})
    return ReadSettings._build_arr_instances(ReadSettings.__new__(ReadSettings), cfg, "sonarr")

  def test_path_mapping_is_projected(self):
    out = self._instances({"sonarr": {"main": {"url": "http://s:8989", "apikey": "k", "path-mapping": "/media/tv=/data/tv,/a=/b"}}})
    assert out[0]["path-mapping"] == {"/media/tv": "/data/tv", "/a": "/b"}

  def test_ipv6_host_keeps_brackets_and_default_ports(self):
    out = self._instances({"sonarr": {"main": {"url": "http://[::1]/sonarr/"}, "tls": {"url": "https://s.example"}}})
    by_section = {i["section"]: i for i in out}
    assert by_section["main"]["host"] == "[::1]"
    assert by_section["main"]["port"] == 80
    assert by_section["main"]["webroot"] == "/sonarr"
    assert by_section["sonarr-tls"]["port"] == 443
    assert by_section["sonarr-tls"]["ssl"] is True


class TestOperatorActionableErrors:
  def test_audit_interval_and_concurrency_zero_degrade(self):
    cfg = SmaConfig.model_validate({"daemon": {"audit": {"interval-seconds": 0, "concurrency": 0}}})
    assert cfg.daemon.audit.concurrency == 0

  def test_scheme_less_url_error_names_key_and_fix(self):
    with pytest.raises(ValidationError) as exc:
      SmaConfig.model_validate({"services": {"sonarr": {"main": {"url": "sonarr:8989"}}}})
    text = str(exc.value)
    assert "services.sonarr.main.url" in text
    assert "use http://sonarr:8989" in text

  def test_trusted_networks_error_names_key_and_fix(self):
    with pytest.raises(ValidationError) as exc:
      SmaConfig.model_validate({"daemon": {"trusted-networks": ["0.0.0.0/0"]}})
    text = str(exc.value)
    assert "daemon.trusted-networks" in text
    assert "192.168.1.0/24" in text

  @pytest.mark.parametrize("url", ["http://h:0", "http://user:pw@h:8989", "http://h:8989/?a=1", "http://h:8989/#x"])
  def test_port_zero_credentials_query_rejected(self, url):
    with pytest.raises(ValidationError, match="service url"):
      SmaConfig.model_validate({"services": {"radarr": {"main": {"url": url}}}})

  def test_configless_manager_does_not_smoke_test(self, tmp_path):
    from resources.daemon.config import PathConfigManager

    pcm = PathConfigManager(config_file=str(tmp_path / "missing.yml"))
    assert pcm._config_file is None
    assert pcm.smoke_test is False
