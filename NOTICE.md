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

Map preview images are not distributed with LANPilot, except those of TOXIKK (see below).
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
`docs/images/toxikk-server.png` and `docs/images/toxikk-maps.png` show some of them. Rights
holders who want them removed can open an issue.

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
