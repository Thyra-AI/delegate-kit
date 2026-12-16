"""Where delegate-kit keeps its files: the one copy of the rule, for every script and hook. Stdlib only.

Lives in hooks/ because hooks import it with no path setup; compose installs it beside the scripts, and
the bin/ scripts add hooks/ to sys.path when they run from a checkout.
"""
import os

# host -> (environment variable naming its config dir, default path parts under the home directory)
HOSTS = {
    "claude": ("CLAUDE_CONFIG_DIR", (".claude",)),
    "kimchi": ("KIMCHI_CODING_AGENT_DIR", (".config", "kimchi", "harness")),
}


def default_config_dir(host="claude"):
    return os.path.join(os.path.expanduser("~"), *HOSTS[host][1])


def config_dir(host="claude"):
    """The host's own config dir (agents/, skills/, ...)."""
    env = os.environ.get(HOSTS[host][0], "").strip()
    return os.path.expanduser(env) if env else default_config_dir(host)


def kit_dir():
    """<config>/delegate-kit: config.json, calibration.json, state/, bin/.

    $DELEGATE_KIT_DIR wins. The launcher of a non-Claude install sets it, so an installed script never
    has to guess its host (CLAUDE_CONFIG_DIR may well be set on a machine that has both)."""
    return os.environ.get("DELEGATE_KIT_DIR", "").strip() or os.path.join(config_dir(), "delegate-kit")


def state_dir():
    return os.path.join(kit_dir(), "state")
