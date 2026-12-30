"""What the consoles answer to ``cvarlist``, ``cmdlist`` and ``/help``, for the simulators:
excerpts of measured answers. The passwords stand for the values real lists contain."""

from __future__ import annotations

LISTED_PASSWORD = "hunter2 : x - y"  # noqa: S105 - must never show up in a command list

SOURCE_CVARLIST = f"""cvar list
--------------
_restart                                 : cmd      :                  : Shutdown and restart the engine.
addip                                    : cmd      :                  : Add an IP address to the ban list.
ai_block_damage                          : 0        : , "sv"           :{" "}
changelevel                              : cmd      :                  : Change server to the specified map
host_thread_mode                         : 0        :                  : Run the host in threaded mode, (0 = off, 1 = if multicore, 2 = force)
mp_timelimit                             : 0        : , "sv", "nf", "rep" : game time per map in minutes
rcon_password                            : hunter2  : , "norecord"     : remote console password.
sv_gravity                               : 800      : , "sv", "nf", "rep" : World gravity.
sv_infinite_ammo                         : 0        : , "sv", "cheat", "rep" : Player's active weapon will never run out of ammo
--------------
  9 total convars/concommands
"""  # noqa: E501 - as printed
CS2_CVARLIST = """cvar list
--------------
_record                                                                          : cmd              : cheat, norecord, release         : Record a demo incrementally.
adsp_debug                                                                       : 0                : a                                :\x20
mp_timelimit                                                                     : 0                : game, notify, replicated         : game time per map in minutes
--------------
3 total convars/concommands
"""  # noqa: E501 - as printed

GOLDSRC_CMDLIST = """Command List
--------------
addip          \x20
amx_supercomman\x20
bot_nav_toggle_p
bot_nav_toggle_p
changelevel    \x20
plugin_with_a_lo
quit           \x20
richpresence_gam
--------------
 8 Total Commands
CmdList ? for syntax
"""
SVENCOOP_CMDLIST = """Command List
-------------
as_fs_validate_file_usage
rebuildsoundcachefile
toggle_classic_mode
changelevel
changelevel2
quit
-------------
 6 Total Commands
cmdlist ? for syntax
"""
GOLDSRC_CVARLIST = """CVar List
--------------
clockwindow     :    0.500
fps_max         :      100, a
mp_timelimit    :       20, sv
rcon_password   : hunter2
sv_allow_shaders :        1, sv
--------------
  5 Total CVars
CvarList ? for syntax
"""

QUAKE3_CMDLIST = "cmdlist\nstatus\nset\ntouchFile\nmap\nkick\nquit\n6 commands\n"
QUAKE3_VARIABLES = (
    ("       ", "rcon_password", "hunter2"),
    ("S      ", "g_gametype", "0"),
    ("      C", "g_speed", "320"),
    ("S    A ", "sv_hostname", "a server"),
    ("  R    ", "sv_cheats", "0"),
)


def quake3_variable_list(kind: str, pattern: str = "") -> str:
    beginning = pattern.rstrip("*").lower()
    shown = [item for item in QUAKE3_VARIABLES if item[1].startswith(beginning)]
    lines = [f'{flags} {name} "{value}"\n' for flags, name, value in shown]
    return "".join(lines) + f"\n{len(shown)} total {kind}s\n"


FACTORIO_SERVER_HELP = (
    "- Server console commands.\n"
    "/quit - Terminates the server cleanly.\n"
    "/save <name> - Saves the current game with the specified name.\n\n"
)
FACTORIO_HELP = {
    "ban": "/ban <player> <reason> - Bans the specified player.",
    "help": "/h /help <command> - Prints a list of available commands.",
    "kick": "/kick <player> <reason> - Kicks the specified player.",
    "unlock-tips": "/unlock-tips Unlocks all tips and trick entries.",
}


def factorio_help(name: str) -> str:
    known = FACTORIO_HELP.get(name, f'Unknown command Unknown key: "{name}"')
    return f"{FACTORIO_SERVER_HELP}{known}\n"
