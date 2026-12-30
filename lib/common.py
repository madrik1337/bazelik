"""Settings shared by every part of bazelik."""

import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL = sys.platform == "linux"  # inside the distribution, not reaching it from another computer


def load_config():
    """bazelik.json, and over it bazelik.local.json: one computer's own settings, kept out of git."""
    config = {}
    for name in ("bazelik.json", "bazelik.local.json"):
        path = os.path.join(HERE, name)
        if os.path.exists(path):
            with open(path) as f:
                config.update(json.load(f))
    return config


CONFIG = load_config()
ROOT = CONFIG["root"]
HOME = "/home/" + CONFIG["wsl_user"]


def stop(message):
    raise SystemExit("bazelik: " + message)
