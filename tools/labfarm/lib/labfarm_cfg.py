"""labfarm settings: a thin layer over the shared tools/lib/mpk_config.py (ARCHITECTURE.md 3.2).

Tables are `[labfarm.machines.NAME]`, `[labfarm.sync]`, `[labfarm.ci]`, `[labfarm.coord]`, `[labfarm.idle]` in metalportkit.toml;
a key can be overridden by `MPK_LABFARM_<SECTION>_<KEY>`. State lives in `$MPK_HOME/labfarm/`. Test-only fakes: `MPK_LABFARM_TEST_<KEY>`.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
import mpk_config as _c
import mpk_exit as exit_codes

COMP = "labfarm"


def home():
    return _c.state_dir(COMP, create=True)


def table(section=""):
    return _c.table(COMP, section)


def get(section, key, default=None):
    return _c.get(COMP, "%s.%s" % (section, key) if section else key, default)


def path(section, key, default):
    return _c.get_path(COMP, "%s.%s" % (section, key), default)


def machines():
    return table("machines")


def config_path():
    return _c.config_path()


def test_env(key, default=None):
    return os.environ.get(_c.env_name(COMP, "test." + key), default)


def parse(text):
    return _c.parse(text)
