import pytest

from vmware_vcenter_mcp.config import ConfigError, Mode, Settings

BASE = {"VCENTER_HOST": "https://vc.lab.local/", "VCENTER_USER": "u", "VCENTER_PASSWORD": "p"}


def test_defaults_are_safe():
    s = Settings.from_env(BASE)
    assert s.host == "vc.lab.local"
    assert s.mode is Mode.READ_ONLY
    assert s.verify_ssl is True
    assert s.base_url == "https://vc.lab.local"


def test_password_is_not_printed():
    assert "p" not in repr(Settings.from_env({**BASE, "VCENTER_PASSWORD": "hunter2"}).password)


@pytest.mark.parametrize("value", ["read-write", "rw", "READ_WRITE"])
def test_read_write_aliases(value):
    assert Settings.from_env({**BASE, "VCENTER_MCP_MODE": value}).mode is Mode.READ_WRITE


def test_custom_port_in_url():
    assert Settings.from_env({**BASE, "VCENTER_PORT": "8443"}).base_url == "https://vc.lab.local:8443"


def test_missing_vars():
    with pytest.raises(ConfigError, match="VCENTER_PASSWORD"):
        Settings.from_env({"VCENTER_HOST": "x", "VCENTER_USER": "u"})


@pytest.mark.parametrize("key,value", [("VCENTER_MCP_MODE", "yolo"), ("VCENTER_VERIFY_SSL", "maybe")])
def test_bad_values(key, value):
    with pytest.raises(ConfigError):
        Settings.from_env({**BASE, key: value})


def test_insecure_warns(caplog):
    Settings.from_env({**BASE, "VCENTER_VERIFY_SSL": "false"})
    assert "verification is OFF" in caplog.text


def test_password_from_file(tmp_path):
    secret = tmp_path / "pw"
    secret.write_text("from-file\n")
    env = {"VCENTER_HOST": "x", "VCENTER_USER": "u", "VCENTER_PASSWORD_FILE": str(secret)}
    assert Settings.from_env(env).password.get_secret_value() == "from-file"


def test_password_file_missing(tmp_path):
    env = {"VCENTER_HOST": "x", "VCENTER_USER": "u", "VCENTER_PASSWORD_FILE": str(tmp_path / "nope")}
    with pytest.raises(ConfigError, match="VCENTER_PASSWORD_FILE"):
        Settings.from_env(env)
