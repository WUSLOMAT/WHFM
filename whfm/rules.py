"""The rules of a Halo 3 game type, read from its packed gvar 10.1 block for the details.

The block is one stream of bits without gaps: the mode, the variant's header with texts of any length, 476 bits of rules all
modes share, then the mode's own. Every mode from 1 to 10 has to end at the block's end, with at most seven zeros up to the full
byte; any other file is not read at all. Of Escalation Slayer (mode 12) only the shared rules are known.

What the numbers mean stands in resources/halo3_rules.json, with the keys of MCC's own menu texts. It holds only what measured files prove;
a field or a code that is missing there is not shown, but counted when it differs from MCC's standard."""

import json
from pathlib import Path

from . import texts
from .parser import VariantError, chunks, known_layout

TABLE = json.loads((Path(__file__).resolve().parent / "resources" / "halo3_rules.json").read_text(encoding="utf-8"))

# Field widths in bits; negative: a signed number. TRAITS is the block of player traits, 71 bits, that comes up to nine times.
TRAITS = [("damage_resistance", 4), ("shield_recharge", 4), ("shield_vampirism", 3), ("headshot_immunity", 2), ("shield_multiplier", 3),
          ("damage_modifier", 4), ("primary_weapon", -8), ("secondary_weapon", -8), ("initial_grenades", 2), ("infinite_ammo", 2),
          ("recharge_grenades", 2), ("weapon_pickup", 2), ("speed", 4), ("gravity", 3), ("vehicle_usage", 2), ("active_camo", 3),
          ("waypoint", 2), ("aura", 3), ("color", 4), ("motion_tracker", 3), ("motion_tracker_range", 3)]
UNCHANGED = {"primary_weapon": -2, "secondary_weapon": -2}  # a player trait left as it is; 0 for all others, but the Battle Rifle here
HEADER = (5, 1, 64, 64, 64, 32, 32, 32, 4, 3, 16, 64)  # after the texts: creator, dates, sizes, map
SHARED = [("base.flags", 1), ("round.flag_0", 1), ("round.flag_1", 1), ("round.flag_2", 1), ("round.minutes", 8), ("round.limit", 4),
          ("round.early_victory", 4), ("respawn.flag_0", 1), ("respawn.flag_1", 1), ("respawn.flag_2", 1), ("respawn.flag_3", 1),
          ("respawn.lives", 6), ("respawn.team_lives", 7), ("respawn.seconds", 8), ("respawn.suicide_penalty", 8),
          ("respawn.betrayal_penalty", 8), ("respawn.growth", 4), ("respawn.traits_seconds", 6), ("respawn_traits", TRAITS),
          ("social.prefix", 1), ("social.team_changing", 2), ("social.flag_0", 1), ("social.flag_1", 1), ("social.flag_2", 1),
          ("social.flag_3", 1), ("social.flag_4", 1), ("map.flag_0", 1), ("map.flag_1", 1), ("base_traits", TRAITS),
          ("map.weapon_set", -8), ("map.vehicle_set", -8), ("red_traits", TRAITS), ("blue_traits", TRAITS), ("custom_traits", TRAITS),
          ("powerup.red_seconds", 7), ("powerup.blue_seconds", 7), ("powerup.custom_seconds", 7), ("base.team_scoring", 3)]
MODES = {
    1: ("ctf", [("flag_0", 1), ("home_flag_waypoint", 2), ("game_type", 2), ("respawn", 2), ("score_to_win", 6), ("sudden_death_time", -9),
                ("flag_reset_time", 9), ("touch_return_timeout", -6), ("carrier_traits", TRAITS)]),
    2: ("slayer", [("score_to_win", -10), ("kill_points", -5), ("assist_points", -5), ("death_points", -5), ("suicide_points", -5),
                   ("betrayal_points", -5), ("leader_killed_points", -5), ("elimination_points", -5), ("assassination_points", -5),
                   ("headshot_points", -5), ("melee_points", -5), ("sticky_points", -5), ("splatter_points", -5),
                   ("killing_spree_points", -5), ("leader_traits", TRAITS)]),
    3: ("oddball", [("flag_0", 1), ("flag_1", 1), ("score_to_win", -11), ("carrying_points", -5), ("kill_points", -5), ("ball_kill_points", -5),
                    ("carrier_kill_points", -5), ("ball_count", 2), ("ball_spawn_delay", 7), ("ball_inactive_respawn_delay", 7),
                    ("carrier_traits", TRAITS)]),
    4: ("king", [("flag_0", 1), ("score_to_win", 10), ("moving_hill", 4), ("moving_hill_order", 2), ("inside_hill_points", -5),
                 ("outside_hill_points", -5), ("uncontested_hill_bonus", -5), ("kill_points", -5), ("inside_hill_traits", TRAITS)]),
    5: ("sandbox", [("flag_0", 1), ("edit_mode", 2), ("respawn_time", 6), ("player_traits", TRAITS)]),
    6: ("vip", [("flag_0", 1), ("flag_1", 1), ("flag_2", 1), ("score_to_win_round", 10), ("kill_points", -5), ("takedown_points", -5),
                ("kill_as_vip_points", -5), ("vip_death_points", -5), ("destination_arrival_points", -5), ("suicide_points", -5),
                ("vip_suicide_points", -5), ("betrayal_points", -5), ("vip_selection", 2), ("zone_movement", 4), ("zone_order", 1),
                ("influence_radius", 6), ("vip_role_0_traits", TRAITS), ("vip_influence_traits", TRAITS), ("vip_role_2_traits", TRAITS)]),
    7: ("juggernaut", [("flag_0", 1), ("flag_1", 1), ("flag_2", 1), ("score_to_win_round", 9), ("initial_juggernaut", 2), ("next_juggernaut", 2),
                       ("zone_movement", 4), ("zone_order", 1), ("kill_points", -5), ("juggernaut_kill_points", -5),
                       ("kill_as_juggernaut_points", -5), ("destination_arrival_points", -5), ("suicide_points", -5), ("betrayal_points", -5),
                       ("juggernaut_delay", 4), ("juggernaut_traits", TRAITS)]),
    8: ("territories", [("flag_0", 1), ("flag_1", 1), ("respawn_on_capture", 2), ("capture_time", 7), ("sudden_death_time", -10),
                        ("defender_traits", TRAITS), ("attacker_traits", TRAITS)]),
    9: ("assault", [("flag_0", 1), ("game_type", 2), ("respawn", 3), ("enemy_bomb_waypoint", 3), ("score_to_win", 6), ("sudden_death_time", -9),
                    ("bomb_arming_time", 5), ("bomb_disarming_time", 5), ("bomb_fuse_time", 5), ("bomb_reset_time", 6),
                    ("carrier_traits", TRAITS), ("arming_traits", TRAITS)]),
    10: ("infection", [("flag_0", 1), ("safe_havens", 2), ("next_zombie", 2), ("initial_zombies", 5), ("haven_seconds", 7),
                       ("points_zombie_kill", -5), ("points_infection", -5), ("points_haven", -5), ("points_suicide", -5), ("points_betrayal", -5),
                       ("points_last_human", -5), ("zombie_traits", TRAITS), ("first_zombie_traits", TRAITS), ("infection_role_2_traits", TRAITS),
                       ("infection_role_3_traits", TRAITS)]),
}
ESCALATION = 12  # its header comes after eight more bits, a 1 in all eleven files at hand
# What stands above everything else, where the mode has it.
BASICS = ("round.limit", "round.minutes", "slayer.score_to_win", "ctf.score_to_win", "oddball.score_to_win", "king.score_to_win", "assault.score_to_win",
          "vip.score_to_win_round", "juggernaut.score_to_win_round", "respawn.lives", "respawn.seconds", "infection.initial_zombies")


class Bits:
    def __init__(self, data):
        self.value, self.left = int.from_bytes(data, "big"), len(data) * 8

    def read(self, width):
        size = abs(width)
        if size > self.left:
            raise VariantError("invalid_chunk")
        self.left -= size
        found = (self.value >> self.left) & ((1 << size) - 1)
        return found - (1 << size) if width < 0 and found >> (size - 1) else found

    def fields(self, layout, prefix=""):
        found = {}
        for name, width in layout:
            if isinstance(width, list):
                found.update(self.fields(width, f"{prefix}{name}."))
            else:
                found[prefix + name] = self.read(width)
        return found


def read_rules(data):
    """(mode, {field: number}) of a Halo 3 game type, or None when the file is anything else or does not fit exactly."""
    try:
        blocks = list(chunks(data))
        if known_layout(blocks) != "gametype":
            return None
        _, start, size, _, _ = blocks[2]
        bits = Bits(data[start + 12:start + size])
        mode = bits.read(4)
        if mode not in MODES and (mode != ESCALATION or bits.read(8) != 1):
            return None
        bits.read(64)
        for width, most in ((16, 32), (8, 128), (8, 16)):  # name, description, author: up to a zero or the full length
            for _ in range(most):
                if not bits.read(width):
                    break
        for width in HEADER:
            bits.read(width)
        found = bits.fields(SHARED)
        if mode in MODES:
            name, layout = MODES[mode]
            found.update(bits.fields(layout, f"{name}."))
            if bits.left > 7 or bits.read(bits.left):  # only zeros up to the full byte
                return None
        return mode, found
    except VariantError:
        return None


def specification(name):
    """How a field is shown, or None; the player traits have the same fields in every group."""
    group, _, field = name.rpartition(".")
    return TABLE["fields"].get(f"traits.{field}" if group.endswith("_traits") else name)


def value_text(name, number):
    """What a number means: the key of a text or {"number", "unit"}, or None when that is not proven."""
    field = specification(name)
    if field is None:
        return None
    if number == 0 and "zero" in field:
        return field["zero"]
    values = TABLE["values"][field["values"]]
    unit = values.get("unit")
    meaning = values.get("codes", {}).get(str(number))
    if isinstance(meaning, str):
        return meaning
    if meaning:
        number, unit = meaning["number"], meaning.get("unit", unit)
    elif "from" not in values or number < values["from"]:  # a code nobody proved
        return None
    return {"number": number, "unit": unit}


def describe(data):
    """The rules for the page, with keys of texts for the words: {"basics": [row], "groups": [{"name", "rows"}], "compared", "unknown"} or None.
    A row is {"label", "value"}, with "standard" (the standard's value, None when unproven) where it differs from the game type MCC
    ships for this mode. "unknown" counts the other differences: fields and codes whose meaning is not proven."""
    read = read_rules(data)
    if read is None:
        return None
    mode, found = read
    standard = TABLE["standards"].get(str(mode), {}).get("values")
    # Two codes with the same name in MCC's menu (Map Default is both -1 and 0) are no difference anybody could see.
    word = lambda value: texts.text("en", value) if isinstance(value, str) else value
    same = lambda name, number: standard[name] == number or value_text(name, number) is not None and word(value_text(name, number)) == word(value_text(name, standard[name]))
    differing = {name for name, number in found.items() if name in standard and not same(name, number)} if standard else set()

    def row(name):
        """None for what cannot be shown, and for player traits that are left as they are, unless the standard sets them."""
        value = value_text(name, found[name])
        group, _, trait = name.rpartition(".")
        if value is None or group.endswith("_traits") and found[name] == UNCHANGED.get(trait, 0) and name not in differing:
            return None
        return {"label": specification(name)["label"], "value": value, **({"standard": value_text(name, standard[name])} if name in differing else {})}
    groups, told = [], set()
    for group in TABLE["groups"]:
        if group.get("mode", mode) != mode:
            continue
        names = group["fields"] + [f"{group['traits']}.{trait}" for trait in TABLE["traits"] if "traits" in group]
        rows = {name: row(name) for name in names}
        told.update(name for name, shown in rows.items() if shown)
        if any(rows.values()):
            groups.append({"name": group["name"], "rows": [shown for shown in rows.values() if shown]})
    return {"basics": [{"label": shown["label"], "value": shown["value"]} for shown in (row(name) for name in BASICS if name in found) if shown],
            "groups": groups, "compared": standard is not None, "unknown": len(differing - told)}
