#!/usr/bin/env python3
"""Stage the reviewed worker sources and public templates for PoGO Fleet."""

from __future__ import annotations

import argparse
import ast
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize

ROOT = Path(__file__).resolve().parents[2]

# Explicit names prevent private scripts and calibration files added to a checkout
# from silently becoming part of the app. Keep entry points in sync with ALLOWED_SCRIPTS.
MODULES = {
    "": """
add_friends buddy catch clear_pokemon collect_trades daily_trade ender gbl gbl_day gift goplus
luckytrash meltan play priority_trade raidspend remove_friends research special_trade starter
storage_clean storage_favorites trade
""",
    "scripts": """
__init__ battle berry excellent_throw fleet gbl_evaluator inventory_scanner_ios raid_prep
tag_living_dex tag_spare_legendaries
""",
    "sources": """
__init__ adb_resilience android_common android_memory battle_android berry_android berry_ios
bridge_client catch_awarded_android catch_ios catch_rewards claim_gopass claim_research_android
clear_pokemon collect_trades collector_day collector_night collector_proposals config_paths
daily_trade device_owners dex_registration display_sleep ender ender_inventory ender_tag98
ender_transfer evening_status excellent_throw_android excellent_throw_ios fleet_entrypoint
file_lock process_liveness fleet_watchdog gbl_android gbl_day gbl_evaluator gbl_home_recovery gbl_ios gbl_meta
gbl_strategy gbl_vision gift_android gift_ios gift_profile gift_sort goplus_android goplus_ios
goplus_schedule gym_feed host_bridge inventory_scanner_ios ios_attached_devices ios_wda_cleanup
legendary_pokemon lucky_raid_offers luckytrash_android luckytrash_ios map_spawn_android
meltan_box platform_tools pokemon_fleet priority_trade raid_gamedata raid_inventory raid_math raid_meta
raid_offer_scan raid_plan raid_prep_android raid_prep_common raid_prep_ios raid_scan
raid_scan_android raid_scan_ios remote_target remove_friends_android research_powerup
screen_router session_log special_trade starter starter_ios_session starter_trade
storage_autoclean storage_favorites storage_keep_one storage_rescue storage_review
storage_sizes storage_tag_names throw_tuning trade_android trade_approval trade_favorite_names
trade_history trade_ios_android trade_local trade_plan trade_saved_search trading_accounts
vision_ocr
""",
    "pokemon_go_automation": "__init__ __main__ cli",
}
TEMPLATES = (
    "AutoTraderConfig", "berry-ios", "gbl-ios", "gbl-strategy", "ios-android-trader",
    "ios-gifter", "luckytrash-ios", "machines.example", "pokemon-fleet",
)


def payload() -> list[Path]:
    files = [Path(directory, name + ".py") for directory, names in MODULES.items() for name in names.split()]
    files.extend(Path("pokemon_go_automation/templates", name + ".yaml") for name in TEMPLATES)
    files.extend(Path("examples", name + ".example.json") for name in ("clear-pokemon", "collect-trades", "trade-favorites"))
    files.append(Path("docs/LICENSE"))
    return files


def runtime_source(source: Path) -> str:
    """Keep executable code and CLI summaries, excluding historical device notes."""
    text = source.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=source.name)
    # Docstring positions in the AST are UTF-8 byte offsets. Preserve line
    # numbers so that tracebacks still match the development checkout.
    lines = text.encode().splitlines(keepends=True)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        doc = ast.get_docstring(node)
        if not doc:
            continue
        value = node.body[0].value
        summary = doc.splitlines()[0] if node is tree else ""
        value.value = summary
        start, end = value.lineno - 1, value.end_lineno - 1
        prefix = lines[start][:value.col_offset]
        suffix = lines[end][value.end_col_offset:]
        lines[start] = prefix + repr(summary).encode() + (suffix if start == end else b"\n")
        if end > start:
            lines[start + 1:end] = [b"\n"] * (end - start - 1)
            lines[end] = suffix
    text = b"".join(lines).decode()
    lines = text.splitlines(keepends=True)
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type == tokenize.COMMENT:
            row, col = token.start
            lines[row - 1] = lines[row - 1][:col].rstrip() + "\n"
    result = "".join(lines)
    if ast.dump(ast.parse(result)) != ast.dump(tree):
        raise ValueError(f"Export would alter worker logic in {source.name}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new Workflows directory")
    parser.add_argument("--deny-file", type=Path, help="optional external identifier list for check_public_tree")
    args = parser.parse_args()
    dest = args.destination.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("choose a new output directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    files = payload()
    with tempfile.TemporaryDirectory(prefix=".pogo-workflows-", dir=dest.parent) as tmp:
        work = Path(tmp) / "Workflows"
        for relative in files:
            source = ROOT / relative
            if not source.is_file() or source.resolve() != source:
                parser.error(f"missing or redirected input: {relative}")
            target = work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative.suffix == ".py":
                text = runtime_source(source)
                compile(text, str(relative), "exec")
                target.write_text(text, encoding="utf-8")
            else:
                shutil.copyfile(source, target)
                text = target.read_text(encoding="utf-8")
            if re.search(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", text, re.IGNORECASE):
                parser.error(f"possible Bluetooth or network address in {relative}")
        audit = [sys.executable, "-B", str(ROOT / "scripts/check_public_tree.py"), "--root", str(work), "--working-tree"]
        if args.deny_file:
            audit.extend(["--deny-file", str(args.deny_file)])
        subprocess.run(audit, check=True)
        work.rename(dest)
    print(f"Staged {len(files)} files in {dest}")


if __name__ == "__main__":
    main()
