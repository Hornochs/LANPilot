# Notices and provenance

LANPilot is released under the MIT License (see [LICENSE](LICENSE)). This file records
material that originates elsewhere, so the licensing of every part of the repository stays
traceable. Update it in the same change that brings such material in.

## Code derived from Discord-Gameserver-Notifier

[Discord-Gameserver-Notifier](https://github.com/lan-dot-party/Discord-Gameserver-Notifier) is
published under GPL-3.0. Portions written by the LANPilot maintainer may be reused here under
MIT by the author's own grant. Contributions to that project by other people are **not**
covered by this grant and must not be copied.

| LANPilot path | Origin | Author | Notes |
|---|---|---|---|
| _none yet_ | | | |

## Vendored third-party files

All paths are below `src/lanpilot/web/static/vendor/`. Each folder contains the project's
license file. The files are reproduced with `scripts/vendor_frontend.py`, which pins every
package to a version and to the npm registry's integrity hash.

| Path | Project | Version | License |
|---|---|---|---|
| `htmx/htmx.min.js` | [htmx](https://htmx.org) | 2.0.11 | 0BSD |
| `htmx-ext-sse/sse.min.js` | [htmx SSE extension](https://github.com/bigskysoftware/htmx-extensions) | 2.2.4 | 0BSD |
| `tom-select/tom-select.base.min.js`, `tom-select.min.css` | [Tom Select](https://tom-select.js.org) | 2.6.2 | Apache-2.0 |

## Data sources

Map preview images are not distributed with LANPilot, except the ones listed below.
They are fetched at runtime from the sources an administrator enables and stay the property
of their respective owners.

| Path | Origin | License |
|---|---|---|
| `src/lanpilot/catalog/unreal-archive.json.gz` | index (map file name → first screenshot URL and title) built by `scripts/build_unreal_index.py` from the metadata in [unreal-archive-data](https://github.com/unreal-archive/unreal-archive-data); the revision is stored in the file | Unlicense (public domain) |
| `src/lanpilot/catalog/liandri.json.gz` | index (map name → screenshot path) built by `scripts/build_liandri_index.py` from the [Liandri Archives](https://unrealarchive.org/wikis/the-liandri-archives/) mirror; only names and paths are stored, the images are fetched at run time and re-encoded | CC BY-SA 3.0 (wiki text); the screenshots show Epic Games content and are not redistributed |
| `src/lanpilot/catalog/counterstrike.toml` | stock map names, written for LANPilot | MIT, like LANPilot |

## Pictures of the TOXIKK maps

**The files in `src/lanpilot/web/static/maps/toxikk/` are not covered by LANPilot's MIT
license.** They show TOXIKK by REAKKTOR Studios; © REAKKTOR, all rights reserved. LANPilot has
no license for them. They are included because the game is no longer maintained and its
website, the only source of these pictures, may disappear. LANPilot works without them:
deleting the directory brings back the coloured placeholders. The screenshots
`docs/images/toxikk-server.png`, `docs/images/toxikk-maps.png` and `docs/images/dashboard.png` show
some of them. Rights holders who want them removed can open an issue.

Taken on 2026-12-27, scaled down to 960×540 and encoded as WebP. Eleven are from the galleries
on [toxikk.com/maps](https://toxikk.com/maps/), below `https://toxikk.com/wp-content/gallery/`:

| File | Origin |
|---|---|
| `ad-castello.webp` | `map_castello/CSL_01.jpg` |
| `bl-artifact.webp` | `map_artifact/ART_09.jpg` |
| `bl-cube.webp` | `map_cube/CUB_04.jpg` |
| `bl-dekk.webp` | `map_dekk/DKK_05.jpg` |
| `bl-foundation.webp` | `map_foundation/FND_01.jpg` |
| `bl-ganesha.webp` | `map_ganesha/GAN_01.jpg` |
| `cc-artifact_xl.webp` | `map_artifactxl/AXL_08.jpg` |
| `cc-citadel.webp` | `map_citadel/CIT_11.jpg` |
| `cc-ehrgeiz.webp` | `map_ehrgeiz/EHR_16.jpg` |
| `cc-foundation_xl.webp` | `map_foundationxl/FXL_01.jpg` |
| `cc-twin_peaks.webp` | `map_twinpeaks/TWP_02.jpg` |

`tt-caliber.webp` (840×280), which the website does not have, is the preview picture
`LevelPrevs.MAP_Caliber` from the game's package `UDKGame/Content/Toxikk/GFx/CRZGFx.upk`.

## Screenshots of LANPilot

The screenshots in `docs/images/` show LANPilot itself. The map previews in them are not covered
by LANPilot's MIT license: they belong to the owners of the games (among them Valve Corporation,
Activision, Epic Games, Microsoft Corporation, Nadeo / Ubisoft and REAKKTOR).

## Pictures of maps no online source has

**The files in the other directories below `src/lanpilot/web/static/maps/` are not covered by
LANPilot's MIT license either.** They show maps of commercial games and of the communities around
them; the rights belong to the publishers and authors named here. They are included because none
of LANPilot's online sources has a picture of these maps. LANPilot works without them, as
described above, and rights holders who want one removed can open an issue. They were taken on
2026-12-28, scaled down to at most 640 pixels and encoded as WebP. A character that is not safe in
a file name is written as `_`.

| Directory | Files | Origin | Rights |
|---|---|---|---|
| `cs2/` | 2 | the map's picture in the game (`panorama/images/map_icons/screenshots/1080p/<map>`) | © Valve Corporation |
| `csgo/` | 3 | the map's picture in the game (`csgo/maps/<map>.jpg`) | © Valve Corporation and the maps' authors |
| `eldewrito/` | 12 | the map's picture in ElDewrito 0.7.1 (`ui/assets/maps/large/<map>.jpg`) | Halo Online © Microsoft Corporation |
| `hldm/`, `opfor/` | 8 | views rendered for LANPilot from the games' map files | games and textures © Valve Corporation, Gearbox Software and the maps' authors |
| `q3a/` | 4 | the map's picture in the game (`pak6.pk3`, `levelshots/<map>.jpg`) | © id Software |
| `tmforever/` | 1 | the thumbnail stored in the track file | © Nadeo / Ubisoft |
| `ut99/`, `ut2004/` | 63 | the preview picture stored in the map file; for `dm-cbp2-summit` in its texture package `NaThSummit.utx` | games © Epic Games; maps (among them the Community Bonus Packs and the UCMP packs) © their authors |
| `tf2/` | 32 | [Official Team Fortress Wiki](https://wiki.teamfortress.com/), the files below | screenshots of the game © Valve Corporation and the maps' authors |

| File in `tf2/` | File on the wiki |
|---|---|
| `2koth_abbey.webp` | `File:2koth abbey.png` |
| `arena_afterlife.webp` | `File:Arena Afterlife.png` |
| `arena_lumberyard_event.webp` | `File:Arena lumberyard event.png` |
| `cp_ambush_event.webp` | `File:cp ambush event.png` |
| `cp_cargo.webp` | `File:Cp cargo.png` |
| `cp_conifer.webp` | `File:Cp conifer.png` |
| `cp_cowerhouse.webp` | `File:Cp_Cowerhouse.png` |
| `cp_darkmarsh.webp` | `File:Cp darkmarsh.png` |
| `cp_fulgur.webp` | `File:Cp fulgur.png` |
| `cp_outpost.webp` | `File:Cp outpost.png` |
| `cppl_gavle.webp` | `File:Cppl gavle.png` |
| `ctf_pressure.webp` | `File:Ctf pressure.png` |
| `ctf_sidewinder.webp` | `File:Ctf sidewinder.png` |
| `htf_marshlands.webp` | `File:Sd Marshlands.png` |
| `koth_boardwalk.webp` | `File:Koth boardwalk.png` |
| `koth_databank_snowy.webp` | `File:Koth databank snowy.png` |
| `koth_demolition.webp` | `File:Koth demolition.png` |
| `koth_dusker.webp` | `File:Koth Dusker.png` |
| `koth_fjord.webp` | `File:Koth fjord.png` |
| `koth_mannhole.webp` | `File:Koth mannhole.png` |
| `koth_toxic.webp` | `File:Koth toxic.png` |
| `koth_winter_ridge.webp` | `File:Koth Winter Ridge.png` |
| `pd_circus.webp` | `File:Pd circus.png` |
| `pd_nutcracker.webp` | `File:Pd nutcracker.png` |
| `pl_aquarius.webp` | `File:Pl aquarius.png` |
| `pl_citadel.webp` | `File:Pl_citadel.png` |
| `pl_permafrost.webp` | `File:Pl permafrost.png` |
| `pl_sawtooth.webp` | `File:Pl sawtooth.png` |
| `plr_matterhorn.webp` | `File:Plr matterhorn.png` |
| `tow_dynamite.webp` | `File:Tow dynamite.png` |
| `vsh_outburst.webp` | `File:Vsh outburst.png` |
| `zi_blazehattan.webp` | `File:Zi blazehattan.png` |
