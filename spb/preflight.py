"""Validate local assets/configuration without contacting Telegram or Fragment."""
from __future__ import annotations

import argparse
import json
import platform

from .config import VERSION, validate_environment
from .pinyin import asset_summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-config", action="store_true", help="fail when BOT_TOKEN/ADMIN_ID is missing")
    args = parser.parse_args()
    result = {"version": VERSION, "python": platform.python_version(), "assets": asset_summary()}
    try:
        validate_environment()
    except ValueError as exc:
        result["configuration_ready"] = False
        result["configuration_error"] = str(exc)
    else:
        result["configuration_ready"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.require_config and not result["configuration_ready"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
